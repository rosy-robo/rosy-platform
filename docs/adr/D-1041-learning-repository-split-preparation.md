## D-1041 learning 저장소 분리 준비: 경계 시험으로 고정하고, 공유 코드는 플랫폼이 소유하며, 분리는 Harbor 모양이 된 뒤에

**Status:** Accepted (2026-11-17, 사용자 결정 "추천안대로"; 0단계 경계 시험·learning 착지 차선 구현, 나머지 단계와 분리 실행은 별도) 2026-11-30 보류: 이 ADR은 착지하지 못한 채 브랜치에만 있었다. 1인 개발로 바뀌어(D-1092) 저장소를 둘로 나누면 유지비만 늘어 분리 계획(0~5단계)을 멈춘다. 4항 착지 차선은 `land.py`가 은퇴해(D-1055) 해당 없다. 1항 "지금은 분리하지 않는다"만 유효하다.

잇는 결정: [D-427](D-427-platform-three-parts-middleware-operations-learning.md)(파트와 import 규칙) · [D-784](D-784-public-source-private-ops-staging.md)(공개 저장소 하나가 정본) · [D-868](D-868-local-main-first-merge-commit-publish.md)(로컬 main 먼저 착지) · [D-889](D-889-cicd-integration-train-scheduled-publish.md)(착지 열차) · [D-943](D-943-rosy-learning-omx-gpu-detect-bench-record-hub-button.md)(HF 업로드 버튼)

### Context

사용자가 learning(수집·검수·학습·HF 업로드)을 Harbor처럼 별도 GitHub 저장소로 떼어낼 수 있는지 물었다(2026-11-17). Claude 하위 에이전트 2개와 opencode가 2라운드 패널로 조사했다(작업 기록 `Rosy/docs/workspace-records/2026-11-17/learning-split/`).

- Harbor(`robotics-team-1213/harborlogi`)는 ROSY를 HTTP(`RosyClient`)와 Account로만 부르고, `tests/test_module_boundaries.py`가 ROSY 패키지 import를 막는다. 그래서 코드를 공유하지 않는 손님으로 떨어질 수 있었다.
- learning은 다르다. 2026-11-17 main에서 learning↔플랫폼 연결은 682개(learning→바깥 469, 바깥→learning 214)다. `platform_parts.yaml`의 `import_rules`는 import 문만 보고, learning 안 `sys.path` 주입 약 286곳과 경로 문자열이 실제 결합을 숨긴다.
- Harbor 방식이 통하지 않는 덩어리는 셋이다. (1) 셀 PC가 `learning/training/omx/act_inference.py`를 같은 프로세스에서 돌린다(`deploy/robot/omx/cell_act_shadow.py` 등). (2) `perception_runtime`은 로봇 카메라 경로와 학습이 같은 코드를 써야 한다. (3) `learning/envs/isaac`의 mesh·셀 yaml(약 18 MB)을 `tools/sim`, Fleet real2sim, 셀 도구가 직접 읽는다.
- 착지 대기열은 들어오는 착지 7.58건/h, 끝나는 착지 1.46건/h로 12/12가 자주 찬다(2026-11-17 24시간).

### Decision

1. **지금은 분리하지 않는다.** 저장소 안에서 learning을 Harbor 모양(플랫폼이 내는 휠·HTTP·CLI만 씀)으로 만든 뒤 분리한다.
2. **경계를 시험으로 고정한다(0단계).** `test/architecture/test_learning_boundary.py`가 import·경로 문자열·`/`로 이은 폴더 이름을 양방향으로 찾아 `learning_edges.txt`와 집합 비교한다. 새 연결은 실패, 없어진 연결도 목록에서 지워야 통과한다. 목록은 줄기만 한다.
3. **공유 코드는 플랫폼이 소유한다.**
   - `learning/envs/isaac`는 플랫폼 `integrations/simulation/isaac`으로 옮긴다(바깥 소비자 5곳).
   - ACT 추론(`act_inference.py`, `act_owner_capture.py`, `act_two_arm_shadow.py`)은 학습 코드가 아니라 추론 라이브러리이므로 `integrations/policies/lerobot_inference`(D-427이 middleware에 허용한 자리, 아직 없음)로 옮긴다.
   - `perception_runtime`·`core_common`·`contracts/*`는 플랫폼에 두고 설치 가능한 휠로 낸다. learning은 `sys.path` 주입 대신 휠을 설치해 쓴다.
   - `tools/perception/operator_ssh.py`와 `tools/data_paths.py`는 플랫폼 공용으로 남긴다(Pinky SD 준비·calibration·capture가 씀). learning 전용인 `rosy_ml.py`·`rosy_ml_helpers.py`만 learning으로 옮긴다.
4. **learning 착지 차선.** 바뀐 경로가 모두 `learning/`·`test/learning/`인 착지는 별도 상한(`ROSY_LAND_LANE_CAP`, 기본 4)을 갖고, 기다리기만 하는 일반 표를 앞지를 수 있다. 진행 중인 차례와 urgent 표는 앞지르지 않고 차례는 하나씩이라 main 병합·시험은 그대로다(`tools/land_queue.py`).
5. **분리 실행 때의 방식.**
   - 새 저장소는 Harbor처럼 단순 PR CI와 핀 고정 휠로 운영한다. `land.py`를 공유하지 않는다.
   - 계약·런타임 휠은 플랫폼의 GitHub Release 자산으로 내고 정확한 버전으로 고정한다(서브모듈은 `remote_pytest` 번들에 실리지 않아 쓰지 않는다).
   - 모델 코드 서명은 두 저장소 SHA 쌍을 하나의 승인 단위로 삼는다(`rosy-model-code/2`). 모델 PC 갱신기는 그 전에 설치한다.
   - 이력은 `git filter-repo`로 옮겨 옛 경로 이름 변경(126건)을 보존하고 SHA 대응표를 남긴다.
   - 분리 실행 전에 D-784를 대체하고 D-868을 고치는 ADR을 따로 쓴다.

### 단계 (착지 하나씩)

| 단계 | 내용 | 끝났다는 증거 |
|---|---|---|
| 0 | 경계 시험과 목록 | `test_learning_boundary.py` 통과 |
| 1 | 이 ADR | ADR Log 행 |
| 2 | ACT 추론을 `integrations/policies/lerobot_inference`로 | 셀 PC 쪽 import가 새 위치, 목록에서 해당 줄 삭제, OMX 추론 시험 통과 |
| 3 | `rosy_ml*`를 learning으로 | `deploy/site` 모델 코드 목록·시험 갱신, 목록 감소 |
| 4 | `envs/isaac`를 `integrations/simulation/isaac`으로 | `tools/sim`·Fleet real2sim·셀 도구 경로 갱신, 목록 감소 |
| 5 | 휠 배포와 `sys.path` 주입 제거 | learning→플랫폼 연결이 휠·HTTP·계약만 남음 |
| 6 | 분리 실행 | 별도 ADR, 새 저장소 CI 녹색, 서명 SHA 쌍 수용 |

### Consequences

- 0단계 뒤에는 learning 연결을 새로 만드는 착지가 멈춘다. 의도한 동작이며 오류 문구가 목록 재생성 명령을 알려 준다.
- 2·4단계는 셀 PC·시뮬 경로를 옮기므로 원격 시험과 독립 검토가 필요하다. 장치 동작 자체는 바꾸지 않는다.
- 차선은 일반 착지를 최대 `LANE_CAP`개만큼 더 기다리게 할 수 있다. 착지 뒤 24시간 `[metrics]` 줄로 확인하고 나빠지면 되돌린다(D-889 추가 36).
- 비용(패널 추정, 측정 아님): 저장소 안 정리 12~20 인일, 분리 실행 8~12 인일.

### 되돌림

경계 시험이 실제 작업을 막기만 하고 연결이 한 달 동안 줄지 않으면 시험을 경고로 낮추는 대신 이 ADR을 다시 본다. 차선은 `ROSY_LAND_LANE_CAP=0`으로 끌 수 있다.
