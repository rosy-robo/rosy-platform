## D-1093 ADR 수명: Proposed 30일 만료와 대체 관계 표기

**Status:** Accepted (2026-11-30, 사용자 승인 "추천안대로"; 구조 보고서 2026-11-29 3번 권고)

| 결정 | 관계 |
|---|---|
| [D-1092](D-1092-solo-developer-gates.md) 1인 개발 게이트 | 잇는다. 두 사람이 유지할 수 있게 ADR 읽을거리를 줄인다. |
| [D-1090](D-1090-file-count-budget-and-evidence-outside-repo.md) 파일 수 상한 | 지킨다. ADR 영역 상한은 그대로다. |
| D-427·D-429·D-430 | 지킨다. 안전 경로·Safety-Review는 바뀌지 않는다. |

### Context

2026-11-30 기준 ADR은 1,000개가 넘고 그중 Proposed가 239개다. 195개는 30일 넘게 Proposed로 남아 있다. 에이전트는 Proposed ADR을 근거로 인용하기도 해, 결정되지 않은 안이 결정처럼 읽힌다. 새 ADR은 대개 기존 결정과의 관계를 적지 않아, 같은 주제의 ADR이 겹쳐 쌓인다.

### Decision

1. 날짜가 30일 넘은 `Proposed` ADR은 효력을 잃는다. 근거로 인용하지 않는다. 다시 쓰려면 새 변경에서 Accepted 또는 Rejected로 정한다.
2. `rosy_harness.py lint`는 만료된 Proposed의 개수와 가장 오래된 다섯 개를 경고 한 줄로 낸다. 막지는 않는다.
3. 새 ADR은 관계 표에 대체하거나 개정하는 ADR을 적는다. 해당하는 ADR이 없으면 새 영역이라고 적는다.

### Consequences

- 만료 판정은 ADR 머리 3,000자 안 첫 날짜를 쓴다. 날짜가 없는 Proposed는 만료되지 않는다.
- 만료된 195개를 한 번에 정리하지 않는다. 그 주제를 다시 만질 때 정한다.
- 3항은 검사하지 않는 규칙이다. 지켜지지 않으면 lint 검사를 더한다.
