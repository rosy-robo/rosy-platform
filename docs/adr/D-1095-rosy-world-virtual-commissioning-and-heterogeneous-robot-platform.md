## D-1095 ROSY World 목표: 가상 커미셔닝과 이기종 로봇 플랫폼 전환

**Status:** Accepted (2026-12-04, 사용자 지시 및 3자 병렬 패널 합의). 신규 기종 구현·온보딩과 실물(`DEVICE`/`FIELD`) 수용은 별도다.

| 결정 | 관계 |
|---|---|
| [D-1094](D-1094-rosy-world-r2s-s2r-roundtrip-pipeline.md) | 잇는다. D-1094가 단일 정본 `spec`·`verify`·`export`·왕복 파이프라인의 구현 계약을 정했다면, 이 ADR은 그 파이프라인으로 다양한 로봇과 현장을 사전 검증·학습시키는 상위 플랫폼 목표와 온보딩 게이트를 정한다. |
| [D-1088](D-1088-event-driven-coupled-sim-and-fault-controller.md) | 잇는다. 4계층 분리, 이벤트 결합 제어기, 고장 토글 주입과 World 100% 읽기 전용 경계를 플랫폼 표준으로 고정한다. |
| [D-1075](D-1075-rosy-world-offline-demo-and-isaac-observation.md) | 이어받는다. 오프라인 번들의 해시 출처 고정과 Isaac 관측의 읽기 전용 경계를 유지한다. |
| [D-947](D-947-omx-palletizing-sim-models-and-claim-scope.md)·[D-1012](D-1012-omx-sim-pipeline-mujoco-to-isaac-and-gazebo-ros-contract.md) | 잇는다. MuJoCo(기하·비전·정책 후보), Isaac Sim(PhysX 접촉·슬립·렌더), Gazebo(ROS 2 계약·다대수 주행)의 역할과 주장 범위를 섞지 않는다. |
| [D-427](D-427-platform-three-parts-middleware-operations-learning.md)·[D-429](D-429-five-concerns-control-port-and-site-devices.md)·[D-430](D-430-safety-as-a-separate-concern.md) | 지킨다. 3파트·다섯 관심사·안전 별도 체인(`Arbiter → Safety Guard → 단일 writer`)·`DeviceControlPort`와 `Safety-Review` 규율을 바꾸지 않는다. 새 최상위 `world/` 폴더를 만들지 않는다. |
| [D-182](D-182-policy-does-not-know-sim-names.md) | 지킨다. 안전·명령·내비게이션 등 운영 제품 코드는 시뮬 파티션·도메인 리터럴과 고장 주입 분기를 갖지 않는다(0건). |
| [D-1090](D-1090-file-count-budget-and-evidence-outside-repo.md)·[D-1092](D-1092-solo-developer-gates.md)·[D-1093](D-1093-adr-proposed-lapse-and-relations.md) | 지킨다. 파일 수 상한·외부 스크래치 증거·1인 유지 게이트를 지키며 만료된 Proposed ADR을 권위로 인용하지 않는다. |

### Context

ROSY World를 단순 3D 뷰어나 시뮬레이터 3개(Gazebo · MuJoCo · Isaac Sim)의 좌표 정합 도구로만 보면, 새 로봇(AMR·매니퓰레이터·그리퍼) 도입, 대수 확장, 새 현장 이전, AI 정책(ACT/VLA) 업데이트마다 바닥부터 수작업으로 다시 검증하는 1회성 프로젝트에 머문다. 실제 현장 사고와 병목은 단일 로봇 내부보다 **이기종 로봇 간 경계**(이동체 간 양보·교착, 이동체–팔 화물 인계 오차와 출발 인터락, 벨트–양팔 타이밍, 센서 단절·USB 이탈·409 상태 충돌)에서 발생하며, 이를 실물 장비로 먼저 시험하는 것은 비용·시간·안전 측면에서 확장할 수 없다.

따라서 ROSY는 실측 현장·로봇 물리 사양에서 재현 가능한 월드를 생성해 **실물 투입 전 가상 커미셔닝(Virtual Commissioning), 이기종 경계·고장 매트릭스 사전 시험, R2S↔S2R 지속 학습 루프**를 수행하는 플랫폼 기준면으로 ROSY World를 정의한다. 동시에 시뮬레이션이나 생성 장면의 통과가 실물 안전·장치 수용으로 과장되거나 읽기 전용 경계가 무너지는 위험을 구조적으로 차단한다.

### Decision

1. **플랫폼 목표 — 선가상 커미셔닝·후실물 투입.** ROSY World의 목표는 특정 로봇 1세트용 시연이 아니라, 신규 로봇·그리퍼·대수 확장·신규 현장·AI 정책을 **실물 배치 전에 격리된 가상 환경에서 먼저 검증·학습시키는 재사용 가능한 플랫폼 기준면**이다. 신규 조합이나 정책은 해당 프로파일의 가상 커미셔닝 영수증 없이 실물 수용 단계로 넘어가지 않는다.
2. **이기종 로봇 4단계 온보딩 계약 (공통 스택 유지 · 물리 사양 교체).**
   - **1단계 사양 등록(Spec Intake):** 새 기체·그리퍼·현장은 형상·질량·관성·구동 한계·센서·인계 기준점과 출처(`cad`/`surveyed`/`assumed`/`generated`)·보정 상태(`NOMINAL`/`synthetic` 표기)·SHA-256을 `rosy.world.spec.v1`(D-1094)으로 등록한다. 누락·불일치 시 내보내기를 거절한다.
   - **2단계 단일 기체·안전 계약(Conformance):** 운영 CORE·Fleet·Safety 코드는 그대로 두고 장치 인터페이스는 어댑터(`DeviceControlPort`, D-429)에서만 수용한다. Gazebo ROS 2 실행 계약(D-1012)과 시뮬 분기 0건(D-182)·안전 정지/폴백(D-430)을 확인한다.
   - **3단계 결합 가상 커미셔닝(Coupled Commissioning):** 이기종 경계(정차 오차→파지 허용치, 적재함 이탈 인터락, 다대수 교차·경합)와 공용 고장 매트릭스(D-1088 7종 경계 고장 + 기종별 필수 고장)를 `ON→차단/폴백→OFF→회복` 폐루프로 검증한다. 파지·접촉은 MuJoCo(기하·후보) → Isaac Sim(PhysX 접촉·슬립) 순서를 지킨다(D-947·D-1012).
   - **4단계 실물 승격 분리(Real Promotion):** 가상 커미셔닝 통과는 사전 게이트(최대 `LOCAL`/`ROS-SIM`)일 뿐이며, 현장 실행·장치 수용(`DEVICE`/`FIELD`)은 독립 실기 시험과 기존 권한 소유자(CORE·Fleet·OMX)가 별도로 판정한다.
3. **R2S↔S2R 지속 학습·개선 루프.** 현장 실패·예외·비정렬 관측을 물리 사양과 회귀 시나리오·고장 토글로 환류하고(R2S), 변형 시나리오로 학습·평가한 정책(ACT/VLA)은 학습 레지스트리에 **L0(실행 권한 0)**로만 등록한다. 실물 실행은 기존 `Arbiter → Safety Guard → 단일 writer`(D-430)와 사람 승인 및 실기 검증 뒤에만 승격한다(S2R).
4. **엄격한 권한 경계와 정직한 증거 판정.**
   - `operations/world`와 `applications/world`는 **100% 읽기 전용**으로 유지하며, 명령 발행·고장 주입·정책 승격·`adapter="real"` 위장을 금지한다(D-1088).
   - 모든 영수증은 엔진·프로파일·정책 해시·시나리오·판정을 기록한다. 스텁은 계약(`contract_pass_physics_pending`), `RTF < 0.9`는 판정 보류(`inconclusive`), MuJoCo 접촉은 후보(`mujoco_geometry_and_contact_candidate`)까지만 주장하며, `real_accepted=true`는 `adapter=="real"` 독립 실기 증거에서만 허용한다(D-1094).
5. **명시적 비목표(Non-Goals).**
   - 최상위 `world/` 폴더 신설, 자체 물리엔진, 새 USD/MJCF/SDF 문자열 생성기 구현을 금지한다(D-427·D-1094 §3 — 검증된 기존 엔진 빌더만 조합한다).
   - 실제 과제나 실기가 없는 이기종 로봇의 추상화·스텁·빈 폴더를 미리 만들지 않는다(D-1090·D-1092 — 기종이 들어올 때 1종씩 어댑터와 사양을 추가한다).
   - 생성형 3D·렌더·합성 데이터로 실물 카메라/물리 보정이나 실기 수용을 대체하지 않는다(D-947).

### Consequences

- **플랫폼 전환 효과:** 공통 CORE·Fleet·Safety 스택을 유지한 채 사양과 어댑터만 교체해 새 로봇·대수·현장을 실물 투입 전에 검증할 수 있어, 장비 구매·현장 배치 전 도달 범위·충돌·교착·장애 복구를 미리 증명할 수 있다.
- **비용과 규율:** 새 기종·현장마다 물리 사양 실측·보정과 어댑터 적합성 검증 비용이 든다. 조합이 늘어날수록 시험 시간이 커지므로 인계·정지·권한 경계를 필수 회귀로 고정하고, 검증된 조합만 증거에 명시한다.
- **잔여 리스크:** 접촉·마찰·센서 잡음·통신 지연의 모델 오차와 합성 데이터 편향은 현장 성능을 과대평가할 수 있다. 모든 가상 통과 결과는 보정 상태와 주장 범위를 함께 표시하며, 실물과의 편차는 다음 R2S 보정과 회귀 시나리오에 반영한다.
