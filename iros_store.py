"""진행 기록과 결제 장부. 브라우저·결제 동작은 하지 않습니다."""
import hashlib
import json
import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

STATUSES = {'미처리', '등록 진행 중', '등록 확인', '해당 주소 없음', '온라인 발급 불가'}

class StopWork(RuntimeError):
    pass

class OnlineIssueUnavailable(StopWork):
    def __init__(self, number, evidence):
        super().__init__('등기명의인 500명 초과로 온라인 발급 불가')
        self.number = number
        self.evidence = evidence


def require(condition, message):
    if not condition:
        raise StopWork(message)

def now():
    return datetime.now().astimezone().isoformat()

def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def save_json(path, data):
    from iros_store_save_fix import save_json as save_with_retry
    return save_with_retry(path, data)

def row_ranges(rows):
    rows = sorted(set(rows))
    if not rows:
        return '없음'
    result = []
    start = previous = rows[0]
    for row in rows[1:]:
        if row == previous + 1:
            previous = row
        else:
            result.append(str(start) if start == previous else f'{start}~{previous}')
            start = previous = row
    result.append(str(start) if start == previous else f'{start}~{previous}')
    return ', '.join(result) + '행'

def normalize_address(value):
    # 표기 동일성만 검사. 동·호수나 지역명을 추측해서 변경하지 않습니다.
    return re.sub(r'\s+', '', value or '')

class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.records = self.root / 'iros_records'
        self.payments = self.root / 'iros_payments'
        self.stop_file = self.records / 'stop.request'

    @contextmanager
    def locked(self):
        self.records.mkdir(parents=True, exist_ok=True)
        path = self.records / 'automation.lock'
        with path.open('a+b') as file:
            file.seek(0, 2)
            if file.tell() == 0:
                file.write(b'0'); file.flush()
            file.seek(0)
            if os.name == 'nt':
                import msvcrt
                try:
                    msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    raise StopWork('다른 자동화가 실행 중입니다.') from None
                try:
                    yield
                finally:
                    file.seek(0)
                    msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                try:
                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    raise StopWork('다른 자동화가 실행 중입니다.') from None
                try:
                    yield
                finally:
                    fcntl.flock(file, fcntl.LOCK_UN)

    def stop_requested(self):
        return self.stop_file.exists()

    def request_stop(self):
        self.records.mkdir(parents=True, exist_ok=True)
        self.stop_file.write_text('stop', encoding='utf-8')

    def clear_stop(self):
        self.stop_file.unlink(missing_ok=True)

    def known_numbers(self):
        numbers = set()
        for path in self.records.glob('*.json'):
            ledger = read_json(path)
            require(isinstance(ledger.get('records'), list), f'진행 기록 형식 확인 필요: {path.name}')
            for record in ledger['records']:
                status = record.get('status')
                require(status in STATUSES, f"알 수 없는 상태: {path.name} / {record.get('row')}행")
                require(status != '등록 진행 중',
                        f"등록 결과 대조 필요: {path.name} / {record.get('row')}행. 자동 재등록하지 않습니다.")
                if status == '등록 확인':
                    number = record.get('property_number')
                    require(number, '등록 확인 기록의 고유번호가 없습니다.')
                    numbers.add(number)
        return numbers

    def load_excel(self, excel):
        from openpyxl import load_workbook
        excel = Path(excel)
        fingerprint = hashlib.sha256(excel.read_bytes()).hexdigest()
        path = self.records / f'{fingerprint}.json'
        old = read_json(path) if path.exists() else None
        if old:
            require(old.get('fingerprint') == fingerprint, '엑셀과 기록 정보가 다릅니다.')
        workbook = load_workbook(excel, read_only=True, data_only=True)
        fresh = {}
        blank = []
        try:
            sheet = workbook.worksheets[0]
            title = sheet.title
            if old:
                require(old['sheet'] == title, '기존 기록과 시트가 다릅니다.')
            for index, (address, name) in enumerate(sheet.iter_rows(min_col=1, max_col=2, values_only=True), 1):
                address = str(address).strip() if address is not None else ''
                name = str(name).strip() if name is not None else ''
                if not address:
                    blank.append(index)
                    continue
                fresh[index] = dict(row=index, address=address, name=name, status='미처리')
        finally:
            workbook.close()
        require(fresh, 'A열에 주소가 없습니다.')
        if old:
            seen = set()
            for record in old['records']:
                row = record['row']
                require(row not in seen and row in fresh, '기록의 행 번호 중복 또는 엑셀 변경을 확인하세요.')
                seen.add(row)
                require(fresh[row]['address'] == record['address'] and
                        fresh[row]['name'] == record.get('name', ''), f'{row}행의 원본과 기록이 다릅니다.')
                fresh[row] = record
        ledger = old or dict(version=2, fingerprint=fingerprint, sheet=title, excel_path=str(excel.resolve()))
        ledger['records'] = [fresh[row] for row in sorted(fresh)]
        ledger['blank_address_rows'] = blank
        return path, ledger

    def mark_online_unavailable(self, ledger_path, ledger, record, number, evidence):
        require(record.get('status') == '미처리', '미처리 행만 온라인 발급 불가로 기록할 수 있습니다.')
        require(not any(key in record for key in (
            'property_number', 'registered_site_address', 'registered_at',
            'registration_attempted_at', 'payment_status', 'payment_batch_id',
        )), '등록·결제 관련 기록이 있습니다. 자동 제외하지 않습니다.')
        require(not self.unresolved(), '미확인 결제가 있습니다. 자동 제외하지 않습니다.')
        require(number not in self.known_numbers(), '이미 등록된 고유번호입니다. 자동 제외하지 않습니다.')
        require(evidence.get('number') == number
                and type(evidence.get('owner_count')) is int
                and evidence['owner_count'] > 500,
                '500명 초과 제한 증거를 확인하지 못했습니다.')
        require(read_json(ledger_path) == ledger, '제외 기록 저장 전 원본 기록이 변경됐습니다.')
        record.update(status='온라인 발급 불가', reason='등기명의인 500명 초과·등기소 방문 필요',
                      excluded_property_number=number, online_unavailable=evidence, updated_at=now())
        save_json(ledger_path, ledger)

    def payment_files(self):
        return sorted(self.payments.glob('*.json'))

    def unresolved(self):
        result = []
        for path in self.payment_files():
            item = read_json(path)
            if item.get('status') == '결제 확인':
                continue
            if item.get('review_status') == '사용자 미결제 확인':
                continue
            result.append((path, item))
        return result

    def batch(self, ledger, basket, start, end):
        require(0 < len(basket) <= 10, '결제대상은 1~10건이어야 합니다.')
        mapping = {}
        for record in ledger['records']:
            if record.get('property_number'):
                mapping.setdefault(record['property_number'], []).append(record)
        numbers = []
        rows = []
        for item in basket:
            number = item['number']
            require(number not in numbers, '결제대상 고유번호가 중복됐습니다.')
            matches = mapping.get(number, [])
            require(len(matches) == 1, '선택한 엑셀과 결제대상을 하나로 대조하지 못했습니다.')
            record = matches[0]
            require(start <= record['row'] <= end, f"범위 밖의 기존 결제대상: {record['row']}행")
            require(record['status'] == '등록 확인' and record.get('payment_status') != '결제 확인',
                    '이미 결제 확인됐거나 등록이 확인되지 않은 건입니다.')
            require(item['purpose'] == '발급' and item['quantity'] == 1 and item['fee'] == 1000,
                    '발급 1통·1,000원 설정이 아닙니다.')
            require(item['record_type'] == '말소사항포함(전부)' and item['privacy'] == '미공개',
                    '등기 설정이 다릅니다.')
            saved_address = record.get('registered_site_address')
            if saved_address:
                require(normalize_address(saved_address) == normalize_address(item['address']),
                        '등록 시 저장한 사이트 주소와 목록이 다릅니다.')
            numbers.append(number); rows.append(record['row'])
        return dict(version=2, id=uuid.uuid4().hex, fingerprint=ledger['fingerprint'],
                    rows=sorted(rows), property_numbers=sorted(numbers), count=len(numbers),
                    amount=len(numbers)*1000, basket=basket, status='준비', created_at=now())

    def commit_batch(self, batch):
        path = self.payments / f"v2_{batch['id']}.json"
        batch['status'] = '결제 진행 중'
        batch['updated_at'] = now()
        save_json(path, batch)
        return path

    def finish_batch(self, batch_path, batch, evidence):
        require(set(evidence) == set(batch['property_numbers']), '결제 결과의 고유번호 집합이 다릅니다.')
        path = self.records / f"{batch['fingerprint']}.json"
        ledger = read_json(path)
        matches = [record for record in ledger['records'] if record.get('property_number') in evidence]
        require(len(matches) == batch['count'] and sorted(record['row'] for record in matches) == batch['rows'],
                '결제 결과를 엑셀 행과 연결하지 못했습니다.')
        for record in matches:
            require(record['status'] == '등록 확인', '등록 상태가 다릅니다.')
            require(record.get('payment_batch_id') in (None, batch['id']), '다른 결제 묶음이 연결돼 있습니다.')
        # 장부를 먼저 확정. 이 다음 단계에서 종료돼도 replay_confirmed()로 복원합니다.
        batch['status'] = '결제 확인'
        batch['items'] = evidence
        batch['confirmed_at'] = batch.get('confirmed_at') or now()
        save_json(batch_path, batch)
        for record in matches:
            item = evidence[record['property_number']]
            record.update(payment_status='결제 확인', payment_batch_id=batch['id'],
                          payment_confirmed_at=batch['confirmed_at'], issue_status='미발급',
                          site_payment_time=item['payment_time'], issue_deadline=item['deadline'],
                          paid_site_address=item['address'])
        save_json(path, ledger)
        return ledger

    def replay_confirmed(self):
        for path in self.payment_files():
            batch = read_json(path)
            if batch.get('version') == 2 and batch.get('status') == '결제 확인':
                self.finish_batch(path, batch, batch['items'])
