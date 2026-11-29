# Design System: ROSY (UI/UX v2.0 · D-1091)

> 계약은 ADR과 계약 시험이 소유한다. 이 문서는 ROSY Platform v2.0(`D-1091`) 설계 요약이며, 충돌 시 ADR·게이트가 우선한다([D-359](docs/adr/D-359-theme-ready-tokens-shared-controls-and-responsive-tiers.md) §8).
> 단일 토큰 원천(SSOT): `tokens.spec.json` → **3 ROSY 대상**(Web [`tokens.css`](shared/web/tokens.css), Android `RosyTheme.kt`/`native-tokens.gradle`, LCD `face`).
> 공용 구조: **`rosy-ds/` 3파일 코어**(`tokens.css` · `components.css` · `ui.js`) vs **`rosy-runtime/`**(전송·WebRTC·`fleet-client.js`·`scope.js`·3D). 레지스트리 [`surfaces.yaml`](shared/web/surfaces.yaml) · 견본 [`styleguide.html`](middleware/robot_ui/robot/styleguide.html).
> **3대 ROSY 기둥(Pillars)**: `site-ops`(Fleet·Monitoring·World·Overhead·Calibration) · `robot-pilot`(Robot Console·Pilot·LCD Face) · `learning`(Perception Curation·Review·Evaluation).
> 정적 부품 검증: `fleet_components.py --check`(Fleet 9문서, [D-906](docs/adr/D-906-fleet-static-components-layout-roles.md)·[D-909](docs/adr/D-909-fleet-procedure-document-components.md)), `review_shell.py --check`(Learning 12문서, [D-910](docs/adr/D-910-learning-static-shell-components.md)).

## 1. 철학·읽는 순서·정보 밀도 ([D-280](docs/adr/D-280-calm-intelligence-product-design-philosophy.md) · [D-926](docs/adr/D-926-ui-reading-order-depth-and-wording.md))

**Creative North Star: "차분한 지능에 은은한 따뜻함"** — 무채색 캔버스 위에 뜻이 있을 때만 색을 쓰고, 따뜻함은 ROSY 장미색과 짧고 정중한 한국어 문장에 둔다. 기준 해상도는 1366×768 · 1920×1080 · 390×844 · 320×568, 본문·레이블 최소 12px(`--text-micro`), 터치 면적 44px 이상이다.

1. **아는 만큼 말한다.** 증거 네 상태(`fresh`/`delayed`/`disconnected`/`unavailable`)를 구분하고 미확인을 정상처럼 그리지 않는다(`unavailable`은 점선 테).
2. **안전과 핵심 상태 우선.** 비상 정지는 모든 폭 첫 화면에 보인다. 주 명령은 고대비 중립(`primary`)이며 화면당 하나다.
3. **복잡함 제어·정지·접힘 상한.** 막힌 단추는 `reason`으로 이유를 밝히고, 장식 애니메이션을 금지한다([D-220](docs/adr/D-220-stillness-contract-zero-motion-budget.md)). 접힘 상한은 화면당 `<details> <= 8` / `nesting == 0`(중첩 금지)다.

| 층 | 담는 것 | 표시 규칙 |
|---|---|---|
| 1 안전 | 비상 정지, 지금 막는 위험 | 앱 바 오른쪽 고정 · 위험 띠 맨 위 한 줄 |
| 2 지금 상태 | 이 화면·대상의 현재 | 제목 아래 한 줄 · 정상은 색 없음(`ink`) |
| 3 할 일 | 주 동작 하나와 입력 | `primary` 흰 채움 화면당 1개 · 보조 `quiet` |
| 4 근거 | 이유·출처·시각·신선도 | `--text-micro` 한 줄 · 평면 접힘 또는 탭 |
| 5 진단 | 원시 값·내부 코드·리비전 | 접힌 개발 진단만 · `undefined`/`null` 노출 금지 |

- **깊이와 메뉴**: 0 앱(`ground-deep`) → 1 영역(레일) → 2 화면(`--surface-canvas`) → 3 대상(`--surface-raised`) → 4 확인·진단. 카드 속 카드는 두지 않고, 주 메뉴(1단) → 화면(2단) → 대상 상세(최대 3단)를 지킨다.
- **어휘와 부품**: 제목 `--text-title`, 구획 `--text-body`+`--weight-emphasis`, 본문 `--text-body`(숫자 `--mono` `tabular-nums`), 레이블만 `--text-label`. 본문·레일은 아이콘+이름을 함께 보이고 파일 입력은 `.file-picker` 또는 `createFilePicker`를 쓴다.

### 조합 어휘
표면마다 다른 이름으로 다시 만들던 묶음을 한 이름으로 부른다. 새 부품이나 화면별 사본을 만들기 전에 이 표를 먼저 본다. 이름은 `test_content_vocabulary.py`가 지킨다. 화면 머리 두 줄과 세 칸 틀 줄의 "지금 쓰는 곳"은 HTML 경로이며 서버 응답만 보인다([D-978](docs/adr/D-978-screen-heads-show-server-answers-and-one-composition-table.md)).

| 개념 | 정본 이름 | 지금 쓰는 곳 |
| --- | --- | --- |
| 측정 행(이름–값) | `.ui-readout` · `.ui-readback` | 로봇 카드, Fleet 상세, 견본 |
| 작업 목록 행 | `.ui-task-row` · `taskRow()` | 로봇 작업, Fleet 작업 선택 |
| 절차 단계 | `.ui-stage-track` · `.ui-stage` | `applications/fleet/web/installation/install.html` · `applications/fleet/web/cell/cell.html` · `middleware/robot_ui/robot/styleguide.html` · `learning/curation/perception/review_app_web/learning.html` · `learning/curation/perception/review_app_web/index.html` · `learning/curation/perception/review_app_web/pixels.html` · `learning/curation/perception/review_app_web/omx.html` · `learning/curation/perception/review_app_web/vlm.html` |
| 화면 머리 수치 띠 | `.ui-readout[data-form="strip"]` | `applications/fleet/web/work/policy.html` · `applications/fleet/web/cell/cell.html` · `middleware/robot_ui/robot/styleguide.html` · `middleware/robot_ui/robot/panels/host/system.js` |
| 증거 블록 | `<ui-evidence>` · `<ui-empty>` | 로봇 카드, Fleet 큐 |
| 절차 작업 열 | `.ui-sidebar` | 설치·정비, Fleet 작업 선택 |
| 매체 칸 | `.ui-pane[data-pane]` | 로봇 셸, 감지·카메라 |
| 세 칸 틀 | `.ui-stage-grid` | `applications/calibration/web/index.html` · `applications/fleet/web/index.html` · `learning/curation/perception/review_app_web/evaluate.html` · `middleware/robot_ui/robot/styleguide.html` · `shared/web/template.html` |

### 절차 단계 상태 기본값
- `.ui-stage-track`의 단계 상태는 `done` · `now` · `blocked` · `todo` 넷이며, `data-state`가 없으면 `todo`다.

## 2. 색상·토큰 법칙 ([D-624](docs/adr/D-624-ui-role-token-closure.md) · [D-639](docs/adr/D-639-operational-ui-role-token-closure.md))

- `tokens.spec.json`이 Web(`tokens.css`)·Android·LCD 3대 ROSY 대상의 단일 색·척도 원천이다. 웹 화면은 `/common/tokens.css`만 읽으며 원시 색(hex/rgb/oklch) 직접 선언과 `ui-*` 덧칠은 금지다([D-82](docs/adr/D-82-oklch.md) · [D-202](docs/adr/D-202-danger-is-a-fill-alarm-text-contrast-contract.md) · [D-214](docs/adr/D-214-text-contrast-floor.md) · [D-976](docs/adr/D-976-palette-from-product-scales-and-dense-tool-targets.md)).
- ROSY 장미(`--brand-rose*`)는 워드마크와 선택된 레일 위치 표식 두 곳만 쓴다([D-277](docs/adr/D-277-rosy-brand-colour-tokens.md)).
- 테마는 어둡게/밝게/시스템(`tokens.css` `[data-theme="light"]`, `theme.js`)을 제공하며 팔레트·파생·역할 3층을 따른다.

| 역할 | 토큰 | 용도 |
|---|---|---|
| 화면 바탕 / 들어간 면 | `--surface-canvas` / `--surface-recessed` | 기본 캔버스 / 지도·영상 프레임 |
| 보고 / 조작 면 | `--surface-flat` / `--surface-raised` | 읽기 정보 / 조작 패널·카드 |
| 본문 / 보조 / 위험 위 글 | `--text-primary` / `--text-secondary` / `--text-on-danger` | 위계·가독성(`--text-on-danger`는 위험 채움 전용) |
| 경계선 · 조작 경계 | `--border-subtle`/`default`/`strong` · `--control-line` | 구분선 · 3:1 이상 단추·입력 테두리 |
| 상태 색 | `--status-crit` / `--status-warn` / `--nominal*` | 확인된 위험·주의만 채움/글자(미확인은 중립·점선) |
| 정체성 · 선택 · 포커스 | `--series-*`, `--robot-*`, `--selection`, `--focus-ring` | 데이터·선택 표식(`--selection-edge`), 포커스 링 |

## 3. 앱 셸·관제 배치·안전 불변식 ([D-741](docs/adr/D-741-unified-app-shell-seats.md) · [D-658](docs/adr/D-658-fleet-app-bar-design.md) · [D-945](docs/adr/D-945-unified-app-shell-fleet-bar-layout.md))

- **공용 셸 (`app-shell.css`)**: 새 문서는 [`template.html`](shared/web/template.html)에서 시작한다. 문법은 `spatial` · `exception` · `focal` · `procedure`(`--sidebar-track`) 넷이며 `ui-subnav`·`ui-rail` 좌석을 고정한다.
- **Fleet 앱 바 & 위계 ([D-629](docs/adr/D-629-live-cockpit-map-dock-panel.md) · [D-540](docs/adr/D-540-fleet-console-structure-v2.md))**: 네 영역(`identity` · `status` · `actions` · `safety`) 한 줄 유지(320px까지 겹침 없음, D-668 테마 순환 단추). `/console`은 `map-stage` + 우측 `robot-dock` + 좌측 `robot-panel`로 구성한다.
- **독립 작업 선택 (`createTaskChooser()`)**: `ui-subnav`에 현재 영역 작업을 올리고 선택 시 해당 패널만 연다([D-439](docs/adr/D-439-navigation-and-layout-principles.md) · [D-461](docs/adr/D-461-task-first-web-navigation.md)).
- **비상 정지와 취소 분리 ([D-421](docs/adr/D-421-fleet-cancel-all-driving-separate-from-latched-estop.md) · [D-1043](docs/adr/D-1043-viewer-may-press-the-fleet-site-estop.md))**: `#estop` · `#shell-estop`은 `ui-button kind="irreversible"` + `[data-always-live]`로 역할·잠금과 무관하게 항상 활성화되며 관찰자도 누를 수 있다. 래치 없는 취소·중단은 `kind="quiet"`다.

## 4. 경계·기술 정책·5개 시험 스위트 (`D-1091`)

- **3계층 모듈 경계**: ① **L1 파일 내부**(`export` 금지), ② **L2 앱 공용**(`applications/fleet/web/shared/`), ③ **L3 플랫폼 공용**(`shared/web/` `/common/*` — **`rosy-ds/` 3파일 코어** vs **`rosy-runtime/`**). 미사용 공개 이름·복제 본문은 `test_shared_dedupe.py`가 상한 래칫으로 막는다.
- **Preact 동결·은퇴 정책 (Preact freeze/retirement)**: `preact-ui.js` · `vendor/htm-preact.esm.min.js`는 **동결**한다. 신규 Preact 화면 도입을 금지하며, 기존 사용처는 네이티브 커스텀 엘리먼트와 `rosy-ds/` 3파일 코어로 단계적 은퇴한다.
- **감독 우회·CSP 금지 (D1)**: 도크·패널·워크스페이스는 `/api/fleet/pipeline/` 우회 호출을 할 수 없다. 스크립트의 `el.style` · `style="..."` 속성은 금지(`CONSOLE_CSP style-src 'self'`, `test_no_element_style.py`)다.
- **5개 논리 UI 시험 스위트 (`shared/web/test/ui_test_suites.json`, 파일당 `<= 1500`줄)**:
  1. `1_tokens_and_parity` — `tokens.spec.json`·팔레트·대비·테마·Android/LCD 토큰 일치
  2. `2_components_and_gallery` — `rosy-ds/` 공용 부품·견본·단일 언어·중복 상한
  3. `3_shell_ia_and_density` — 공용 셸·레일·반응형 3단·`surfaces.yaml`·기준선·밀도
  4. `4_safety_a11y_and_csp` — 항상 살아있는 비상 정지·불가역 분리·접근성·운용자 어휘·CSP
  5. `5_cross_app_sync` — `/common` 자산 허용 목록·전송/WebRTC 계약·거버넌스 카탈로그
