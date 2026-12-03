## D-1096 OMX Track B는 7단계·단계별 산출물 하나로 나누고, 계산은 작업 명세로만 요청한다

**Status:** Proposed (2026-12-04, 사용자 지시). 시뮬·학습 실행과 실물 수용은 별도다(계산은 NVIDIA 장비가 들어온 뒤).

잇는 결정: [D-427](D-427-platform-three-parts-middleware-operations-learning.md)·[D-429](D-429-five-concerns-control-port-and-site-devices.md)·[D-430](D-430-safety-as-a-separate-concern.md) · [D-584](D-584-remote-tests-only.md)(노트북 pytest 금지) · D-793(학습 정책은 실물 팔에 직접 닿지 않음) · D-911 · [D-947](D-947-omx-palletizing-sim-models-and-claim-scope.md)(MuJoCo는 기하만 답함) · D-1024(셀 팔 동작은 cell-job-api).

### D-427 · D-429 · D-430 관계

| 기준 결정 | 이 ADR과의 관계 | 변경 여부 |
|---|---|---|
| D-427 (모듈 분할 소유) | 새 최상위 폴더 없음. 단계 산출물은 기존 `deploy/robot/omx`(셀 PC)·`tools/sim`·`tools/remote`(계산 계층) 안에 둔다 | 유지 |
| D-429 (CORE·드라이버 분리) | 스키마는 OMX 셀 쪽 계약이다. CORE·드라이버 계약에 필드를 섞지 않는다 | 유지 |
| D-430 (safety 별도 관심사) | safety 태그 경로를 바꾸지 않는다. 작업 명세·후보·기록은 제안 전용이고 실행 권한이 없다 | 유지 |

### Context

1. 계산이 특정 호스트에 묶였다. `omx_loop.py`·`omx_real2sim.py`·`omx_twin_night.py`가 "ai"/"model" 역할, venv 경로, 호스트별 코어 수를 코드에 박았다. `remote_pytest`는 `host_caps`로 능력 기반 배치를 하는데 OMX 시뮬 경로는 쓰지 않았다.
2. "임의 강체"가 상자 가정이다(기준 사이트 복사본 + 잰 높이). 물체 형상과 파지 후보가 따로 없다.
3. 기록이 끊겼다. proposal, dataset record, act-shadow, attempts.jsonl, promotion receipt가 각자 스키마를 가진다.
4. Phase 1~3은 개발 순서이지 책임 경계가 아니다.

### Decision

**1. 7단계, 단계마다 산출물 하나.**

| 단계 | 하는 일 | 계산 위치 | 산출물 |
|---|---|---|---|
| ① 관측 | 카메라 묶음 + 이동 감지 게이트 | 셀 PC | observation (기존) |
| ② 물체 모델 | 깊이 점군 → 분할 → OBB·볼록 외곽·윗면 높이·잡을 수 있는 폭·신뢰도. 카탈로그는 사전 정보 | 셀 PC | `rosy.omx-object-model.v1` |
| ③ 파지 후보 | 외곽에서 양면 파지 후보를 만들고 도달·집게 폭·셀 고정물 충돌로 순위 | 셀 PC | `rosy.omx-grasp-candidates.v1` |
| ④ 검증 | 상위 후보를 MuJoCo 쌍둥이에서 기하 확인(D-947) | 계산 작업 | verify-result |
| ⑤ 실행 | cell-job-api → cell_auto_pick + 손목 폐루프, 정책은 Shadow | 셀 PC | attempts.jsonl (기존) |
| ⑥ 기록 | 한 시도 ID로 ①~⑤를 묶고 기존 스키마는 참조만 한다 | 노트북·셀 | `rosy.omx-attempt-record.v1` |
| ⑦ 학습·승격 | 혼합 기준 → 학습 → 시뮬 평가 → L1/L2/L3 | 계산 작업 | mix manifest, round, promotion receipt (기존) |

**2. 계산 작업 명세 `rosy.omx-compute-job.v1`.** 계산이 필요한 일(④, 시뮬 시연, ⑦)은 직접 실행하지 않고 명세 파일로 만든다: `kind`(sim_verify·sim_episodes·train·eval), `code_sha`, `inputs[{path,digest}]`, `argv`(허용된 도구 CLI 한 줄, `omx_loop.guard` 그대로), `requires`(능력 이름), `outputs`, `state`(queued·waiting_for_host·running·done·failed). 검증기는 argv가 remote_sim이면 `--sha`·`--needs`가 명세와 같은지, 명령에 ssh·adb가 없는지 본다. 구현: `tools/sim/omx_loop.py`.

**3. 능력 배치.** `host_caps`에 `nvidia_gpu`·`mujoco_egl`·`lerobot`을 더한다(파일 존재로 탐지). `remote_sim.py --needs`가 능력을 모두 가진 호스트만 고른다. 없으면 `waiting_for_host`로 멈추고 아무것도 돌리지 않는다. venv 경로는 `host_caps.CAPABILITIES` 한 곳이고 도구는 `host_caps.python()`으로 읽는다. 명시 `--host`(ai·model)는 그대로 쓸 수 있다.

**4. 계약 이름.** object-model.v1, grasp-candidates.v1, compute-job.v1, attempt-record.v1. 앞의 둘과 attempt-record는 후속 PR이 만든다.

**5. 안전.** 이 구조의 모든 새 코드는 제안 전용이다. 실물 팔에는 cell-job-api로만 닿는다(D-793·D-911·D-1024). 시뮬 결과는 기하 증거다(D-947).

### Consequences

- 새 NVIDIA 장비는 lab-hosts 한 줄과 provision으로 붙고 코드 수정이 없다. `lerobot` venv 설치는 그 장비 준비 때 만든다(지금 provision 스크립트 없음).
- 능력은 파일 존재만 본다(GPU·EGL 동작 시험 아님). 처음 오동작이 나면 스모크로 올린다.
- `omx_twin_night.py`의 호스트별 `--jobs`(model 6, ai 3)는 단일 `--jobs`(기본 3)로 합쳤다. 기록된 선택이다: 모델 PC 밤 처리량은 레인당 절반으로 준다. 필요하면 `--jobs 6`을 준다. 호스트 코어 수에서 자동으로 정하지 않는다(GPU 장비의 값은 아직 모른다).
- 계산 작업이 remote_sim으로 가면 `cmd --` 뒤 명령은 종류별 OMX 도구 한 줄이어야 한다(sim_verify=teacher validate, sim_episodes=teacher run·skill, train=policy round, eval=policy evaluate). 셸 메타문자와 두 번째 명령은 거절한다.
- 시뮬·학습은 이 ADR 범위에서 실행하지 않는다.
