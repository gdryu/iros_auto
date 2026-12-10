"""사용자가 검증한 인터넷등기소 화면 경로. 출력 버튼은 조작하지 않습니다."""
import re
import time
from urllib.parse import urlsplit

from iros_store import OnlineIssueUnavailable, StopWork, now, normalize_address, require, save_json

PREFIX = 'mf_wfm_potal_main_wfm_content_'
TIMEOUT = 60000
SEARCH_PATH = '/biz/Pr20ViaRlrgSrchCtrl/retrieveSmplSrchList.do'
NO_RESULT = '입력하신 검색조건에 대한 결과가 없습니다.'
EXISTING = "결제할 등기사항증명서가 존재합니다.결제를 원하시면 '확인' 버튼, 추가를 원하시면 '취소' 버튼을 선택하시기 바랍니다."
FINAL = """1. 최초 열람 후 1시간 내에만 재열람(출력포함)할 수 있습니다.
'재열람' 메뉴를 선택하여 확인바랍니다.
* 단, 발급의 경우 1회만 출력이 가능합니다.
2. 수수료 결제 완료 후 다음 사항에 모두 해당하는 경우에만 결제취소가 가능합니다.
* 당일 결제건 중 함께 결제한 단위로만 결제취소가 가능합니다.
수수료 결제를 요청하시겠습니까?"""
HOSTS = ('www.iros.go.kr', 'iros.go.kr')

def compact(text):
    return ''.join(text.split())

def is_search_response(response):
    url = urlsplit(response.url)
    return url.hostname in HOSTS and url.path == SEARCH_PATH and response.request.method == 'POST'

def search_count(data):
    require(isinstance(data, dict) and isinstance(data.get('paginationInfo'), dict)
            and isinstance(data.get('dataList'), list), '검색 응답 구조가 다릅니다.')
    count = data['paginationInfo'].get('totalRecordCount')
    require(type(count) is int and count >= 0, '검색 건수를 읽지 못했습니다.')
    if count <= 1:
        require(len(data['dataList']) == count, '검색 건수와 결과 목록이 다릅니다.')
    return count

def online_unavailable_evidence(text, number):
    value = compact(text)
    blocked = '선택하신등기사항증명서는등기명의인이500명을초과합니다.'
    visit = '인근등기소로직접방문하여열람·발급요청하시기바랍니다.'
    heading = re.search(r'입력하신부동산은등기명의인과다등기부\(([\d,]+)명초과\)입니다', value)
    if not (blocked in value and visit in value and heading):
        return None
    count = int(heading.group(1).replace(',', ''))
    require(count > 500, '등기명의인 수가 500명 초과인지 확인하지 못했습니다.')
    require(set(re.findall(r'\b\d{4}-\d{4}-\d{6}\b', text)) == {number},
            '온라인 발급 제한 화면의 고유번호가 대상과 다릅니다. 자동 제외하지 않습니다.')
    return dict(number=number, owner_count=count, reason='등기명의인 500명 초과',
                notice=blocked, visit_notice=visit, checked_at=now())

import iros_screen_resume_fix as screen_resume_fix

class Site:
    def __init__(self, browser):
        self.browser = browser
        pages = [page for context in browser.contexts for page in context.pages
                 if not page.is_closed() and urlsplit(page.url).hostname in HOSTS]
        require(len(pages) == 1, '전용 엣지에서 인터넷등기소 탭을 하나만 열어주세요.')
        self.page = pages[0]
        self.unexpected = []
        self.page.on('dialog', self.on_dialog)
        self.page.on('popup', lambda popup: self.unexpected.append('새 팝업 창'))
        self.find_frame()
        self.last_search = 0.0

    def on_dialog(self, dialog):
        # 결제정보가 오류에 포함될 수 있어 알림 본문은 로그에 기록하지 않습니다.
        self.unexpected.append('브라우저 알림: 화면에서 직접 확인 필요')

    def find_frame(self):
        return screen_resume_fix.wait_for_frame(self, self._find_frame_once)

    def _find_frame_once(self):
        candidates = []
        for frame in self.page.frames:
            if urlsplit(frame.url).hostname not in HOSTS:
                continue
            fields = frame.locator(f'[id="{PREFIX}sbx_smpl_swrd___input"]')
            basket = frame.get_by_text('결제대상 확인', exact=True)
            issue = frame.locator(f'td[id^="{PREFIX}grd_nview_nissue_list_cell_"][data-col_id="real_indi_cont"]')
            payment = frame.get_by_text('선불전자지급수단 결제 정보', exact=True)
            if (any(el.is_visible() for el in fields.all()) or any(el.is_visible() for el in basket.all())
                    or any(el.is_visible() for el in issue.all()) or any(el.is_visible() for el in payment.all())):
                candidates.append(frame)
        require(len(candidates) == 1, '간편검색·결제대상·미발급 목록 중 한 화면을 열어주세요.')
        self.frame = candidates[0]

    def item(self, suffix):
        return self.frame.locator(f'[id="{PREFIX}{suffix}"]')

    def visible(self, text):
        return any(el.is_visible() for el in self.frame.get_by_text(text, exact=True).all())

    def messages(self):
        return [el for el in self.frame.locator('[id$="_wframe_txt_content"]').all() if el.is_visible()]

    def popup_button(self, message, label):
        suffix = {'확인': '_btn_confirm2', '취소': '_btn_cancel2'}[label]
        identifier = message.get_attribute('id')
        require(identifier and identifier.endswith('_txt_content'), '안내창 ID가 다릅니다.')
        locator = self.frame.locator(f'[id="{identifier.removesuffix("_txt_content")}{suffix}"]')
        require(locator.count() == 1 and locator.is_visible() and locator.is_enabled()
                and locator.inner_text().strip() == label, '안내창 버튼을 확인하지 못했습니다.')
        return locator

    def guard(self, allowed=None):
        require(
            not self.unexpected,
            '새 알림·팝업이 발생했습니다. 화면을 확인하세요.',
        )

        messages = self.messages()

        require(
            len(messages) <= 1,
            '여러 안내창이 열려 있습니다.',
        )

        if messages:
            message = messages[0]
            text = message.inner_text()

            if compact(text) == compact(
                "해당 화면은 로그인이 필요한 화면입니다."
            ):
                raise StopWork(
                    "사이트에서 로그인이 필요하다고 안내했습니다. "
                    "자동 복구·등록·결제를 중단합니다. "
                    "전용 엣지에서 안내를 확인하고 직접 다시 로그인하세요. "
                    "로그인 후 기존 메뉴 2번에서 같은 엑셀을 선택해 "
                    "사이트 목록과 보존된 기록을 먼저 대조하세요. "
                    "시작 행은 최신 기록 확인 후 지정하세요."
                )

            if allowed and allowed(text):
                pass

            elif compact(text) == compact(EXISTING):
                self.popup_button(
                    message,
                    '취소',
                ).click(timeout=TIMEOUT)

                message.wait_for(
                    state='hidden',
                    timeout=TIMEOUT,
                )

                print('기존 결제대상 안내 → 취소')

            elif not (allowed and allowed(text)):
                raise StopWork(
                    '예상과 다른 사이트 안내가 나타났습니다. '
                    '자동으로 닫지 않습니다.'
                )

        if not (
            messages
            and allowed
            and allowed(messages[0].inner_text())
            and messages[0].is_visible()
        ):
            for modal in self.frame.locator(
                '[role="dialog"], '
                '[role="alertdialog"], '
                '[aria-modal="true"]'
            ).all():
                require(
                    not modal.is_visible(),
                    '확인이 필요한 대화상자가 있습니다.',
                )

    def click(self, locator, label, allowed_after=None):
        self.guard()
        try:
            locator.wait_for(state='visible', timeout=TIMEOUT)
            require(locator.count() == 1 and locator.is_enabled(), f'{label}: 사용할 수 없는 요소입니다.')
            if label == '부동산 열람·발급':
                # 펼쳐진 웹 메뉴는 포인터 이동 중 닫힐 수 있어 정상 키보드 활성화를 사용합니다.
                # 숨김 요소를 강제로 클릭하거나 DOM 이벤트를 직접 호출하지 않습니다.
                locator.focus(timeout=TIMEOUT)
                require(locator.is_visible() and locator.is_enabled(), '메뉴 포커스 후 표시 상태가 바뀌었습니다.')
                locator.press('Enter', timeout=TIMEOUT)
            else:
                locator.click(timeout=TIMEOUT)
        except StopWork:
            raise
        except Exception:
            raise StopWork(f'{label}: 클릭 또는 화면 전환 확인 실패. 자동 재클릭하지 않습니다.') from None
        self.guard(allowed=allowed_after)

    def wait_heading(self, text, unavailable_number=None):
        deadline = time.monotonic() + TIMEOUT / 1000
        while time.monotonic() < deadline:
            self.guard()
            if unavailable_number is not None:
                evidence = online_unavailable_evidence(
                    self.frame.locator('body').inner_text(), unavailable_number
                )
                if evidence is not None:
                    raise OnlineIssueUnavailable(unavailable_number, evidence)
            if self.visible(text):
                return
            self.page.wait_for_timeout(200)
        raise StopWork(f'{text}: 화면 전환 대기 시간 초과')

    def exact_control(self, text):
        # 메뉴·배너와 혼동하지 않도록 실제 보이는 실행 요소만 찾습니다.
        matches = []
        for el in self.frame.locator('a, button, input[type="button"], input[type="submit"]').all():
            if not el.is_visible():
                continue
            label = el.evaluate("el => (el.innerText || el.value || '').trim()")
            if compact(label) == compact(text):
                matches.append(el)
        require(len(matches) == 1, f'{text}: 실행 요소 {len(matches)}개. 화면 확인 필요')
        return matches[0]

    def open_search(self):
        self.guard()
        add = self.item('btn_add')
        if add.count() == 1 and add.is_visible() and add.is_enabled():
            self.click(add, '추가')
        else:
            span = self.frame.locator('[id="mf_wfm_potal_main_wf_header_gen_depth1_0_spa_top_menu1"]')
            submenu = self.frame.locator('[id="mf_wfm_potal_main_wf_header_gen_depth1_0_gen_depth2_0_gen_depth3_0_btn_top_menu3a"]')
            if not (submenu.count() == 1 and submenu.is_visible()):
                self.click(span.locator('xpath=ancestor::a[1]'), '상단 열람·발급')
            self.click(submenu, '부동산 열람·발급')
        deadline = time.monotonic() + TIMEOUT / 1000
        while time.monotonic() < deadline:
            self.guard()
            field = self.item('sbx_smpl_swrd___input')
            if field.count() == 1 and field.is_visible() and field.is_editable():
                self.page.wait_for_timeout(500)
                self.guard()
                return
            self.page.wait_for_timeout(200)
        raise StopWork('검색 화면 복귀를 확인하지 못했습니다.')

    def ensure_basket(self):
        # 미발급 목록에서 복귀할 때는 기존 결제대상 안내의 '확인'으로
        # 목록에 진입합니다. 새 주소 검색 복귀에서는 '취소'를 사용합니다.
        self.guard()
        if self.visible('결제대상 확인'):
            return
        links = [el for el in self.frame.get_by_text('결제대상목록', exact=True).all() if el.is_visible()]
        if len(links) == 1:
            self.click(links[0], '결제대상목록')
            self.wait_heading('결제대상 확인')
            return
        span = self.frame.locator('[id="mf_wfm_potal_main_wf_header_gen_depth1_0_spa_top_menu1"]')
        submenu = self.frame.locator('[id="mf_wfm_potal_main_wf_header_gen_depth1_0_gen_depth2_0_gen_depth3_0_btn_top_menu3a"]')
        if not (submenu.count() == 1 and submenu.is_visible()):
            self.click(span.locator('xpath=ancestor::a[1]'), '상단 열람·발급')
        expected = lambda text: compact(text) == compact(EXISTING)
        self.click(submenu, '부동산 열람·발급', allowed_after=expected)
        deadline = time.monotonic() + TIMEOUT / 1000
        while time.monotonic() < deadline:
            self.guard(allowed=expected)
            messages = self.messages()
            if len(messages) == 1 and expected(messages[0].inner_text()):
                message = messages[0]
                self.popup_button(message, '확인').click(timeout=TIMEOUT)
                message.wait_for(state='hidden', timeout=TIMEOUT)
                self.wait_heading('결제대상 확인')
                return
            if self.visible('결제대상 확인'):
                return
            links = [el for el in self.frame.get_by_text('결제대상목록', exact=True).all() if el.is_visible()]
            if len(links) == 1:
                self.click(links[0], '결제대상목록')
                self.wait_heading('결제대상 확인')
                return
            self.page.wait_for_timeout(200)
        raise StopWork('결제대상목록에 자동 진입하지 못했습니다. 직접 해당 화면을 연 뒤 다시 실행하세요.')

    @staticmethod
    def cell(row, column):
        locator = row.locator(f'td[data-col_id="{column}"]')
        require(locator.count() == 1, f'목록 열 확인 필요: {column}')
        return locator.inner_text().strip()

    def basket(self):
        self.wait_heading('결제대상 확인')
        text = self.frame.locator('body').inner_text()
        pos = text.find('결제대상 확인')
        match = re.search(r'전체\s*([\d,]+)\s*건', text[pos:pos+300])
        require(match is not None, '결제대상 건수 확인 실패')
        total = int(match.group(1).replace(',', ''))
        rows = [row for row in self.frame.locator('tr:has(td[data-col_id="real_pin"])').all() if row.is_visible()]
        require(total == len(rows) and total <= 10, '전체 목록을 읽지 못했거나 10건을 초과했습니다.')
        result = []
        for row in rows:
            quantity = row.locator('td[data-col_id="bpay_tcnt"] select option:checked')
            require(quantity.count() == 1, '통수 확인 실패')
            fee = self.cell(row, 'view_fee').replace(',', '')
            require(fee.isdigit() and quantity.inner_text().strip().isdigit(), '통수·수수료 형식 오류')
            result.append(dict(number=self.cell(row, 'real_pin'), address=self.cell(row, 'real_addr_prt'),
                               purpose=self.cell(row, 'usg_cls_name'), fee=int(fee),
                               quantity=int(quantity.inner_text().strip()), record_type=self.cell(row, 'abs_cls_name'),
                               privacy=self.cell(row, 'show_cls_name')))
        require(len({item['number'] for item in result}) == len(result), '결제대상 고유번호 중복')
        return result

    def search(self, address, gap):
        def pins(value):
            found = set()

            if isinstance(value, dict):
                for key, child in value.items():
                    key = re.sub(r'[^a-z0-9]', '', str(key).lower())

                    if key in ('realpin', 'pin', 'propertynumber'):
                        found.update(pins(child))

                if found:
                    return found

                for child in value.values():
                    found.update(pins(child))

            elif isinstance(value, list):
                for child in value:
                    found.update(pins(child))

            elif isinstance(value, (str, int)) and not isinstance(value, bool):
                text = str(value).strip()

                if re.fullmatch(r'\d{4}-\d{4}-\d{6}', text):
                    found.add(text)

                elif re.fullmatch(r'\d{14}', text):
                    found.add(f'{text[:4]}-{text[4:8]}-{text[8:]}')

            return found

        def unit(text, suffix):
            matches = re.findall(
                r'(?<![0-9A-Za-z])(?:제\s*)?([0-9]+|[A-Za-z]+)\s*'
                + suffix,
                text,
            )

            if not matches:
                return None

            value = matches[-1]
            return str(int(value)) if value.isdigit() else value.upper()

        delay = gap - (time.monotonic() - self.last_search)

        if delay > 0:
            self.page.wait_for_timeout(int(delay * 1000))

        self.guard()

        field = self.item('sbx_smpl_swrd___input')
        field.wait_for(state='visible', timeout=TIMEOUT)
        field.fill(address)

        require(
            field.input_value() == address,
            '주소 입력값 불일치',
        )

        self.last_search = time.monotonic()

        with self.page.expect_response(
            is_search_response,
            timeout=TIMEOUT,
        ) as pending:
            self.click(self.item('btn_smpl_srch'), '검색')

        response = pending.value
        require(response.status == 200, '검색 통신 오류')

        try:
            data = response.json()
        except Exception:
            raise StopWork('검색 응답 해석 실패') from None

        count = search_count(data)
        print('검색 응답:', count, '건')

        require(
            field.input_value() == address,
            '검색 도중 주소가 바뀌었습니다.',
        )

        if count == 0:
            self.wait_heading(NO_RESULT)
            return None

        require(
            count == 1,
            '여러 건이 검색됐습니다. 직접 확인이 필요합니다.',
        )

        response_pins = pins(data['dataList'][0])

        require(
            len(response_pins) == 1,
            '검색 응답에서 고유번호를 하나로 구분하지 못했습니다. '
            '자동 선택하지 않습니다.',
        )

        expected_pin = next(iter(response_pins))
        deadline = time.monotonic() + TIMEOUT / 1000

        while time.monotonic() < deadline:
            self.guard()

            require(
                field.input_value() == address,
                '확인 중 주소가 바뀌었습니다.',
            )

            boxes = self.frame.locator(
                f'input[name="G_{PREFIX}'
                'grd_smpl_srch_rslt___checkbox_chk_sel"]'
            )

            if (
                boxes.count() == 1
                and boxes.is_visible()
                and boxes.is_checked()
            ):
                row = boxes.locator('xpath=ancestor::tr[1]')
                text = row.inner_text()

                numbers = re.findall(
                    r'\b\d{4}-\d{4}-\d{6}\b',
                    text,
                )

                if numbers == [expected_pin]:
                    for suffix in ('동', '호'):
                        expected = unit(address, suffix)
                        actual = unit(text, suffix)

                        require(
                            expected is None or expected == actual,
                            f'주소 불일치: 원본 {expected}{suffix}, '
                            f'검색 결과 {actual or "확인 불가"}{suffix}. '
                            '등록하지 않고 멈춥니다.',
                        )

                    print(
                        '검색 응답·화면 고유번호 및 '
                        '원본 동·호수 확인 완료.'
                    )
                    return expected_pin

            self.page.wait_for_timeout(200)

        raise StopWork(
            '검색 응답과 화면의 고유번호가 일치하는 결과를 '
            '확인하지 못했습니다. 이전 화면 결과로 진행하지 않습니다.'
        )

    def add_one(self, store, ledger_path, ledger, record, before, number):
        require(
            number not in store.known_numbers()
            and number not in {item["number"] for item in before},
            "이미 기록되거나 담긴 부동산입니다. 중복 정지합니다.",
        )

        self.click(self.item("btn_next"), "검색 결과 다음")
        self.wait_heading("부동산 소재지번 선택", unavailable_number=number)

        selected = []

        for row in self.frame.locator("tr").all():
            if not row.is_visible():
                continue

            if number not in (row.text_content() or ""):
                continue

            boxes = row.locator('input[type="checkbox"]')

            if boxes.count() == 1 and boxes.is_checked():
                selected.append(row)

        require(
            len(selected) == 1,
            "동일 부동산 선택 확인 실패",
        )

        self.click(self.item("btn_next"), "소재지번 다음")
        self.wait_heading("용도 및 추가사항 선택", unavailable_number=number)

        require(
            number in self.frame.locator("body").inner_text(),
            "부동산고유번호 불일치",
        )

        issue = self.item("rad_usg_cls_input_1")

        require(
            issue.count() == 1,
            "발급 선택 항목 확인 실패",
        )

        if not issue.is_checked():
            self.click(
                self.frame.locator(
                    f'label[for="{PREFIX}rad_usg_cls_input_1"]'
                ),
                "발급(출력) 선택",
            )

        settings = [
            ("rad_usg_cls_input_0", False),
            ("rad_usg_cls_input_1", True),
            ("rad_usg_cls_input_2", False),
            ("rad_usg_cls_input_3", False),
            ("chk_rgs_mttr_cls_input_0", False),
            ("chk_rgs_mttr_cls_input_1", False),
            ("rad_rgs_rec_view_cls_cd_input_0", True),
            ("rad_rgs_rec_view_cls_cd_input_1", False),
        ]

        for suffix, expected in settings:
            control = self.item(suffix)

            require(
                control.count() == 1
                and control.is_visible()
                and control.is_checked() == expected,
                f"발급 설정 확인 필요: {suffix}",
            )

        optional = self.item("chk_rgs_mttr_cls_input_2")

        require(
            optional.count() == 0
            or (
                optional.count() == 1
                and not optional.is_checked()
            ),
            "영구보존문서목록 설정 확인 필요",
        )

        kind = self.item("sel_cpab_kncd_input_0")

        require(
            kind.count() == 1
            and kind.locator("option:checked")
            .inner_text().strip() == "말소사항포함",
            "등기기록 유형 확인 필요",
        )

        self.click(self.item("btn_next"), "용도 설정 다음")
        self.wait_heading("(주민)등록번호 공개여부 확인")

        private = self.frame.get_by_label(
            "미공개",
            exact=True,
        )

        require(
            private.count() == 1
            and private.is_visible()
            and private.is_checked(),
            "미공개 확인 실패",
        )

        self.guard()

        require(
            number not in store.known_numbers(),
            "등록 직전 중복 발견",
        )

        record.update(
            status="등록 진행 중",
            property_number=number,
            updated_at=now(),
        )
        save_json(ledger_path, ledger)

        self.click(self.item("btn_next"), "결제대상 등록")
        self.wait_heading("결제대상 확인")

        # 이전 단계의 숨겨진 셀은 제외합니다.
        # 실제 결제대상 표에 보이는 고유번호만 확인합니다.
        deadline = time.monotonic() + TIMEOUT / 1000

        while time.monotonic() < deadline:
            self.guard()

            cells = self.frame.locator(
                f'td[id^="{PREFIX}grd_bpay_obj_list_cell_"]'
                '[data-col_id="real_pin"]'
            )

            visible = [
                cell
                for cell in cells.all()
                if cell.is_visible()
                and cell.inner_text().strip() == number
            ]

            require(
                len(visible) <= 1,
                "결제대상에 동일 고유번호가 중복됐습니다.",
            )

            if visible:
                after = self.basket()
                break

            self.page.wait_for_timeout(200)

        else:
            raise StopWork(
                "실제 결제대상 표에서 등록 결과를 "
                "확인하지 못했습니다. "
                "재등록하지 말고 목록을 대조하세요."
            )

        require(
            len(after) == len(before) + 1
            and {item["number"] for item in after}
            == {item["number"] for item in before} | {number},
            "등록 결과 확인 실패",
        )

        added = [
            item
            for item in after
            if item["number"] == number
        ][0]

        require(
            added["purpose"] == "발급"
            and added["quantity"] == 1
            and added["fee"] == 1000
            and added["record_type"] == "말소사항포함(전부)"
            and added["privacy"] == "미공개",
            "등록한 내용이 예상과 다릅니다.",
        )

        record.update(
            status="등록 확인",
            registered_site_address=added["address"],
            updated_at=now(),
        )
        save_json(ledger_path, ledger)

        return after

    def summary(self, batch):
        for suffix, expected, unit in [('lbl_bpay_req_amt', batch['amount'], '원'),
                                       ('lbl_bpay_req_acnt', batch['count'], '건')]:
            field = self.item(suffix)
            require(field.count() == 1 and field.is_visible(), '결제 요약 확인 실패')
            match = re.fullmatch(r'([\d,]+)\s*'+unit, field.inner_text().strip())
            require(match is not None and int(match.group(1).replace(',', '')) == expected,
                    '결제 건수·금액이 목록과 다릅니다.')

    def wait_message(self, predicate):
        deadline = time.monotonic()+TIMEOUT/1000
        while time.monotonic() < deadline:
            self.guard(allowed=predicate)
            messages = self.messages()
            if len(messages) == 1 and predicate(messages[0].inner_text()):
                return messages[0]
            self.page.wait_for_timeout(200)
        raise StopWork('예상한 결제 안내창이 나타나지 않았습니다.')

    @staticmethod
    def initial_payment_message(text, batch):
        value = compact(text)
        amount = f"{batch['amount']:,}"
        return (value.startswith('일괄결제시,결제대상목록에있는모든건이')
                and '한번에결제진행됩니다.' in value
                and f"총{amount}원({batch['count']}통)" in value
                and "아니면'취소'버튼을선택하시기바랍니다." in value)

    def prepare_payment(self, batch, credentials):
        initial = lambda text: self.initial_payment_message(text, batch)
        self.click(self.exact_control('일괄결제'), '일괄결제', allowed_after=initial)
        message = self.wait_message(initial)
        # 이 확인은 결제수단 선택 화면으로 이동하는 안내입니다.
        self.popup_button(message, '확인').click(timeout=TIMEOUT)
        message.wait_for(state='hidden', timeout=TIMEOUT)
        deadline = time.monotonic()+TIMEOUT/1000
        while time.monotonic() < deadline:
            self.guard()
            controls = [el for el in self.frame.get_by_text('선불전자지급수단', exact=True).all()
                        if el.is_visible()]
            if len(controls) == 1:
                self.click(controls[0], '선불전자지급수단')
                break
            self.page.wait_for_timeout(200)
        else:
            raise StopWork('선불전자지급수단 탭 확인 실패')
        self.wait_heading('선불전자지급수단 결제 정보')
        self.summary(batch)
        fields = [('sbx_emoney_code1___input', credentials['code1']),
                  ('sbx_emoney_code2___input', credentials['code2']), ('sct_emoney_pwd', credentials['password'])]
        for suffix, value in fields:
            self.guard()
            field = self.item(suffix)
            require(field.count() == 1 and field.is_visible() and field.is_editable(), '결제정보 입력칸 확인 실패')
            try:
                field.fill(value, timeout=TIMEOUT)
                matches = field.input_value() == value
            except Exception:
                raise StopWork('결제정보 입력 실패. 비밀값이 포함될 수 있어 오류 원문은 숨깁니다.') from None
            require(matches, '결제정보 입력값 유지 확인 실패')
        suffixes = ['chk_whl_agree_input_0', 'chk_base_agree_input_0', 'chk_pg_trms1_agree_input_0',
                    'chk_pg_trms3_agree_input_0', 'chk_pg_trms4_agree_input_0']
        for suffix in suffixes:
            control = self.item(suffix)
            require(control.count() == 1 and control.is_visible() and control.is_enabled(), '동의 항목 확인 실패')
        if not self.item(suffixes[0]).is_checked():
            self.click(self.frame.locator(f'label[for="{PREFIX}{suffixes[0]}"]'), '전체동의')
        self.frame.wait_for_function('ids => ids.every(id => document.getElementById(id)?.checked)',
                                     arg=[PREFIX+suffix for suffix in suffixes], timeout=TIMEOUT)
        self.guard()
        final = lambda text: compact(text) == compact(FINAL)
        self.click(self.exact_control('결제'), '최종 결제 안내 열기', allowed_after=final)
        return self.wait_message(final)

    def execute_payment(self, store, batch, message, approve):
        require(approve(batch), '결제 승인을 취소했습니다. 결제 요청하지 않았습니다.')
        self.summary(batch)
        require(message.is_visible() and compact(message.inner_text()) == compact(FINAL), '최종 안내가 바뀌었습니다.')
        self.guard(allowed=lambda text: compact(text) == compact(FINAL))
        button = self.popup_button(message, '확인')
        journal_path = store.commit_batch(batch)
        # 이 지점 이후 어떤 오류에도 같은 결제를 자동 재시도하지 않습니다.
        try:
            button.click(timeout=15000)
        except Exception:
            raise StopWork('결제 요청 결과 불확실. 장부를 보존했습니다. 거래내역부터 확인하세요.') from None
        batch['status'] = '결제 결과 확인 필요'
        batch['updated_at'] = now()
        save_json(journal_path, batch)
        return journal_path

    def close_success_and_wait(self):
        deadline = time.monotonic() + 120
        success_seen = False
        clicked = False

        receipt_script = r"""
        body => {
            const norm = text => (text || '').replace(/\s/g, '');

            const shown = el =>
                el.isConnected &&
                el.getClientRects().length > 0 &&
                getComputedStyle(el).visibility !== 'hidden';

            const isSuccess = text =>
                /^요청하신결제에대한승인이완료되었습니다[.!。]?$/.test(
                    norm(text)
                );

            const headings = Array.from(body.querySelectorAll(
                'h1,h2,h3,h4,h5,p,strong,span,[role="heading"],.w2textbox'
            )).filter(el =>
                shown(el) && isSuccess(el.innerText)
            );

            for (const heading of headings) {
                for (
                    let box = heading.parentElement;
                    box && box !== body;
                    box = box.parentElement
                ) {
                    const text = norm(box.innerText);

                    if (
                        !text.includes('거래번호') ||
                        !text.includes('결제금액')
                    ) {
                        continue;
                    }

                    const buttons = Array.from(
                        box.querySelectorAll('*')
                    ).filter(el => {
                        const tag = el.tagName.toUpperCase();

                        const actionable =
                            tag === 'A' ||
                            tag === 'BUTTON' ||
                            tag === 'W2:ANCHOR' ||
                            el.getAttribute('role') === 'button' ||
                            (
                                tag === 'INPUT' &&
                                ['button', 'submit'].includes(el.type)
                            );

                        return actionable &&
                            el.id &&
                            shown(el) &&
                            norm(el.innerText || el.value) === '확인';
                    });

                    if (buttons.length === 1) {
                        return {buttonId: buttons[0].id};
                    }
                }
            }

            return null;
        }
        """

        while time.monotonic() < deadline:
            require(
                not self.page.is_closed() and not self.unexpected,
                "결제 후 새 창·알림 또는 창 닫힘이 발생했습니다. "
                "거래내역을 확인하세요.",
            )

            frames = [
                frame for frame in self.page.frames
                if not frame.is_detached()
                and urlsplit(frame.url).hostname in HOSTS
            ]

            receipts = []

            for frame in frames:
                try:
                    result = frame.locator("body").evaluate(
                        receipt_script,
                        timeout=2000,
                    )
                except Exception:
                    continue

                if result:
                    receipts.append((frame, result["buttonId"]))

            require(
                len(receipts) <= 1,
                "승인 완료창을 하나로 구분하지 못했습니다. "
                "직접 확인하세요.",
            )

            if receipts:
                success_seen = True

                if not clicked:
                    frame, button_id = receipts[0]
                    button = frame.locator(f'[id="{button_id}"]')

                    require(
                        button.count() == 1
                        and button.is_visible()
                        and button.is_enabled(),
                        "승인 완료창의 확인 버튼을 사용할 수 없습니다.",
                    )

                    # 실제 결제를 요청하는 버튼이 아닙니다.
                    # 승인 완료 안내창의 확인만 클릭합니다.
                    clicked = True

                    try:
                        button.click(timeout=15000)
                    except Exception:
                        raise StopWork(
                            "결제는 승인됐지만 완료창 닫기 결과가 "
                            "불확실합니다. 직접 확인하고 재결제하지 마세요."
                        ) from None

                    print(
                        "결제 승인 완료 확인 → 완료창 확인 버튼 클릭."
                    )
                    self.frame = frame

            else:
                for frame in frames:
                    cells = frame.locator(
                        f'td[id^="{PREFIX}grd_nview_nissue_list_cell_"]'
                        '[data-col_id="real_indi_cont"]'
                    )

                    if any(cell.is_visible() for cell in cells.all()):
                        self.frame = frame
                        print("미열람·미발급 목록 도착 확인.")
                        return success_seen

            self.page.wait_for_timeout(250)

        raise StopWork(
            "결제 후 완료창 닫기 또는 신청결과 이동을 "
            "확인하지 못했습니다. 재결제하지 말고 "
            "메뉴 3에서 성공 결과를 대조하세요."
        )

    def issue_visible(self):
        return any(el.is_visible() for el in self.frame.locator(
            f'td[id^="{PREFIX}grd_nview_nissue_list_cell_"][data-col_id="real_indi_cont"]').all())

    def issue_evidence(self, batch):
        require(self.issue_visible(), '신청결과의 미열람·미발급 목록을 열어주세요.')
        wanted = set(batch['property_numbers'])
        result = {}
        for cell in self.frame.locator(
                f'td[id^="{PREFIX}grd_nview_nissue_list_cell_"][data-col_id="real_indi_cont"]').all():
            if not cell.is_visible():
                continue
            text = cell.inner_text().strip()
            numbers = re.findall(r'\b\d{4}-\d{4}-\d{6}\b', text)
            require(len(numbers) == 1, '신청결과 고유번호 해석 실패')
            number = numbers[0]
            if number not in wanted:
                continue
            require(number not in result, '신청결과에 동일 고유번호가 여러 번 있습니다.')
            row = cell.locator('xpath=ancestor::tr[1]')
            require(self.cell(row, 'view_issue') == '발급' and
                    compact(self.cell(row, 'rmnd_bpay_tcnt')) == '1/1통', '미발급 1통 상태 확인 실패')
            result[number] = dict(address=text.replace(number, '', 1).strip(),
                                  payment_time=self.cell(row, 'bpay_dttm'), deadline=self.cell(row, 'view_issue_abl_dttm'))
        require(set(result) == wanted, '결제한 묶음 전체를 미발급 목록에서 찾지 못했습니다. 페이지를 확인하세요.')
        require(all(item['payment_time'] and item['deadline'] for item in result.values()), '결제일시·발급기한 확인 실패')
        # 검색 입력 주소가 아니라 등록 시 사이트에서 확인한 주소와 비교합니다.
        def canonical(text):
            text = re.sub(r'^\[[^\]]+\]\s*', '', text)
            return re.sub(r'[\s,]+', '', text)
        for item in batch.get('basket', []):
            require(canonical(item['address']) == canonical(result[item['number']]['address']),
                    '신청결과와 등록 목록의 사이트 주소 표기가 다릅니다. 자동 확정하지 않습니다.')
        return result
