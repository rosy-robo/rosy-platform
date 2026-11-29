## D-1091 ROSY·HarborLogi UI/UX v2.0 구조 전환 헌법 및 단일 토큰 SSOT (D-345·D-359·D-396·D-329 개정)

**Status:** Accepted (2026-11-29, 사용자 승인 — Track A v2.0 구조 전환). 단계별 PR로 구현한다(`Phase 0–5`).

| 결정 | 관계 |
|---|---|
| D-427·D-429·D-430 | 지킨다. 최상위 폴더 신설 없이 `shared/web/` (`web_common`) 경계를 유지하며 CORE·안전 경로(`D-430`, `D-1043`)와 명령 권한을 바꾸지 않는다. |
| [D-75](D-75-d-7-react.md)·[D-766](D-766-size-limits-split-on-exceed.md)·[D-1067](D-1067-step-back-check-on-pull-requests.md)·[D-1090](D-1090-file-count-budget-and-evidence-outside-repo.md) | 지킨다. 무번들러·CSS 800/JS·Py 600/테스트 1,500줄 상한, PR ≤ 30파일, 파일 수 예산을 준수한다. 토큰 데이터의 빌드 타임 정적 생성은 `D-75`와 양립한다. |
| [D-345](D-345-design-philosophy-reaches-every-surface.md)·[D-359](D-359-theme-ready-tokens-shared-controls-and-responsive-tiers.md)·[D-396](D-396-uiux-consistency-goal-system.md)·D-329 | 개정한다. `tokens.spec.json` + Python stdlib 단일 생성기로 웹·Android·LCD 산출을 일원화하고, `shared/web/`를 `rosy-ds/` vs `rosy-runtime/`으로 구분하며, `contract_reason`을 닫힌 `exempt_contracts`로 축소한다. |

### Context

v1.0 규율 정리 후에도 다섯 구조적 모순이 남아 2026-11-29 3좌석 병렬 패널 토론(Round 7–8)으로 v2.0 구조 전환 5대 축(Shifts 1–5)을 수렴했다.

1. `shared/web/`에 디자인 시스템과 런타임(`webrtc.js`, `meshes/`, `controls/`)이 혼재하고, `test_content_vocabulary.py:108`의 942줄 동결 문구 아래 핵심 UI CSS 6시트(522줄)가 불필요하게 분절됐다.
2. 웹(`tokens.css`, `harborlogi/design/tokens.json`), Android(`native-tokens.gradle` + Pilot `generateNativePalette`), LCD(`info_screen.py` 등)가 3개 엔진으로 갈라져 `test_native_token_export.py:40`이 이미 `Ground` (`0xFF101214` vs `#111113`)와 불일치 상태다.
3. `preact-ui.js` 확산 위험, `fleet_components.py`·`review_shell.py`의 29문서 54마커쌍 중복 셸, Learning 20 HTML, `<details>` 1레벨 과적(`bench_record` 15, `site-map` 14, `fleet/index` 13, `cell` 10), UI ADR 66+편·테스트 ~69파일 파편화가 공존한다.

### Decision

1. **불변 헌법 (Hard Constitution 15 ADR):** `D-75`, `D-82`, `D-202`, `D-214`, `D-218`, `D-220`, `D-277`, `D-280`, `D-371`, `D-421`, `D-766`, `D-1043`, `D-1066`, `D-1067`, `D-1090`은 v2.0에서도 예외 없이 유지한다.
2. **`rosy-ds/` 3진입점 vs `rosy-runtime/` (Shift 1):** 디자인 시스템 정본 진입점을 `rosy-tokens.css`, `rosy-ui.css`(522줄 통합본), `rosy-ui.js` 3개로 정하고 런타임·대형 자산은 `rosy-runtime/`으로 분리한다. `rosy-ui.css`는 `@layer`를 쓰지 않고 기존 6시트 상대 선언 순서를 보존하며, 이행기 동안 `/common/*` 호환 슬라이스와 재내보내기 모듈을 병존시킨다(`test_asset_manifest.py:35` 및 `test_grammar_separation.py` 동시 개정).
3. **`tokens.spec.json` 단일 SSOT (Shift 2):** `shared/web/tokens.spec.json`이 공용 `semantics`·`scales`·브랜드 테마·`domains.harbor.cargo`·`legacyAliases`를 소유하고, Python stdlib 단일 생성기가 `rosy-tokens.css`, `harbor-tokens.css`(`source_commit`·`spec_sha256` 포함), Android Kotlin/`colors.xml`, LCD `rosy_lcd_tokens.py`를 산출한다. ROSY·HarborLogi 웹 산출물의 공용 시맨틱 키·타입은 100% 일치해야 한다.
4. **4대 제품 축 · 단일 셸 · Learning 20→7 (Shift 3):** Site Ops(Fleet·Monitoring·Calibration·World)·Robot & Pilot·Learning(W1~W7, `accounts.html` 301→`/learning#account`)·HarborLogi 4축을 Site App Switcher로 연결하되 2026-11-17 표면 책임과 권한 경계를 바꾸지 않는다. 셸 조립은 `shared/web/nav.json` + `build_shell.py` 1종으로 통일한다.
5. **인지 밀도 상한 & Preact 동결 (Shift 3–4):** `<details>`는 **L1 ≤ 2, L1당 L2 ≤ 3, 페이지 총 ≤ 8, 중첩 = 0**을 HTML·`deploy/`·JS DOM 전역 게이트로 강제하고 `cell.html` SysID/Stage2는 `/console/cell/cal` L4 경로로 분할한다. `preact-ui.js`는 Fleet 기존 9파일 allowlist에 즉시 동결(신규 금지)하며 C1~C4(7파일)를 순차 회수한다(고복잡도 C5 2종은 후속 웨이브).
6. **거버넌스 압축 · 논리 5대 스위트 (Shift 5):** UI/UX 관련 기존 ADR(유지 15·개정 9·일몰 42+)의 살아있는 규격은 `DESIGN.md`와 `shared/web/rosy-ds/spec.yaml`로 모으고 역사 ADR은 삭제 없이 상태만 마킹한다. UI 테스트는 물리 `.py ≤ 1,500줄`을 유지한 채 **논리 5대 스위트**(`1_tokens_and_parity`, `2_components_and_gallery`, `3_shell_ia_and_density`, `4_safety_a11y_and_csp`, `5_cross_app_sync`)로 운영하고, `harborlogi`는 독립 CI에서 해시·`CARGO_COLORS`·CSP를 검증한다.

### Consequences

- Phase 0(본 ADR·네이티브 토큰 시험 복구·Preact 9파일 동결) 및 Phase 1(`tokens.spec.json`·생성기)부터 이후 PR까지 `D-1067`(PR ≤ 30파일)과 `D-584`(`remote_pytest.py`) 게이트를 따라 순차 착지한다.
- HTML 통합·파일 이동 PR은 `test_review_shell_components.py`, `test_no_element_style.py`, `test_content_vocabulary.py`, `test_layout_canon.py`, `test_ui_inventory_pin.py` 등 핀·래칫 상수를 동일 PR에서 함께 갱신한다.
