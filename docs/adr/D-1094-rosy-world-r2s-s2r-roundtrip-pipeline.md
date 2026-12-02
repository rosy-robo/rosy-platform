## D-1094 ROSY World R2S→S2R 왕복 파이프라인

**Status:** Accepted (2026-12-01, 사용자 지시 및 3자 병렬 패널 합의)

| 결정 | 관계 |
|---|---|
| [D-427](D-427-platform-three-parts-middleware-operations-learning.md)·[D-429](D-429-five-concerns-control-port-and-site-devices.md) | 지킨다. 개발자 도구는 기존 `tools/sim` 아래에 두고 새 최상위 폴더를 만들지 않는다. |
| [D-430](D-430-safety-as-a-separate-concern.md) | 지킨다. 안전 태그 경로·매니페스트·Safety-Review를 바꾸지 않는다. 파이프라인은 읽기 전용 증거만 만든다. |
| [D-182](D-182-policy-does-not-know-sim-names.md) | 지킨다. 안전·명령·내비게이션 코드는 시뮬 파티션과 도메인 리터럴을 모른다. 이 도구는 제품 코드가 import하지 않는다. |
| [D-480](D-480-sim2real-three-tiers-and-gap-registry.md) | 잇는다. RTF 미달을 `inconclusive`로 두고 M·R·D·infra 갭을 보고서에 남긴다. |
| [D-947](D-947-omx-palletizing-sim-models-and-claim-scope.md)·[D-1012](D-1012-omx-sim-pipeline-mujoco-to-isaac-and-gazebo-ros-contract.md) | 잇는다. MuJoCo 접촉은 후보일 뿐 PhysX·실물 수용이 아니다. |
| [D-1075](D-1075-rosy-world-offline-demo-and-isaac-observation.md) | 이어받는다. 4080·Isaac Live 현장 수용은 이 결정으로 대신하지 않는다. |
| [D-1088](D-1088-event-driven-coupled-sim-and-fault-controller.md) | 재사용한다. `CoupledSimController`와 7단계·`min_valid_rtf: 0.9`를 결합 매니페스트에 묶는다. |

### Context

`world_261026` 인계 묶음은 지도·기하·Isaac 렌더를 검증했지만 물리 등록 파일은 묶음마다 달랐다.
4080 기본 인계에는 `equipment/`가 없고, 장비 인계에는 `site-registration.json`이 없으며,
navigable-handoff-v8에만 세 물리 자산이 모두 있다. spec·verify·export에 단일 fail-closed 계약이 없어
누락된 등록 파일이 있어도 번들이 만들어질 수 있었다. 스텁 증거가 접촉·실물 수용으로 읽히는 위험도 있었다.

### Decision

1. `tools/sim/world_r2s_pipeline.py`가 `SHA256SUMS.txt`를 먼저 검증하고 `rosy.world.spec.v1`을 만든다.
   물리 자산 누락은 숨기지 않고 `missing_physical_assets`에 적는다. `verify`는 해시·물리·parity·
   G1 경로·S3 한계·맵 게이트 6검사를 하고, `export`는 파일을 쓰기 전에 거절한다.
2. 해시 제외 항목은 `generated_utc`와 자기 다이제스트 하나다. 같은 입력의 내보내기는 바이트가 같다.
3. `export`는 감사된 `build_isaac_site_scene.build`에 묶는다. USD·MJCF·SDF 문자열 생성기를 새로 만들지 않는다.
   Isaac·MuJoCo·Gazebo·결합 번들은 각자 다이제스트를 `export-manifest.json`에 올린다.
4. `tools/sim/world_sim_roundtrip.py`가 `rosy.world.roundtrip-report.v1`을 만든다.
   해시·parity 불일치는 거절, RTF < 0.9는 `inconclusive`, 스텁은 `contract_pass_physics_pending`다.
   `real_accepted`는 `adapter == "real"`이고 parity와 7단계가 모두 통과한 증거에서만 true다.
5. 보고서는 번들 `data/r2s-s2r-report.json`에 원자적으로 기록하고 `SHA256SUMS.txt`를 갱신한다.
   표준 라이브러리와 기존 repo 모듈만 쓴다.

### Consequences

- 4080 기본·장비 인계는 등록 파일이 없어 `refused`다. navigable-handoff-v8만 export된다.
- 맵 게이트가 `unconfirmed`면 경고와 `unconfirmed` 판정을 남긴다. `--require-verified`는 이를 막는다.
- 이 증거는 LOCAL이며 장치·현장 수용이 아니다. 실물 판정은 기존 수용 절차에 남는다.
