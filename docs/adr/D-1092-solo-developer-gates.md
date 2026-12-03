## D-1092 1인 개발 게이트 정리 (review-gate 은퇴·기록 봇 주기·원격 시험 완화)

**Status:** Accepted (2026-11-29, 사용자 승인 "추천안대로", "지금 팀원들이 아니라 너와 내가 다 같이 해야 해서"). 1·2항은 이 ADR과 같은 PR에서 구현한다. 3항은 2026-12-04에 구현했다(사용자 "브라우저 시험은 로컬 말고 gh에서"). `pr_land.ci_runnable`은 브라우저 opt-in만 붙은 invocation을 PR CI 몫으로 보고, CI는 Fleet 밖 브라우저 파일도 STRICT로 돌린다. 시뮬레이터·Isaac·OMX 어댑터·학습 venv 파일만 시험 PC 증거로 남는다.

| 결정 | 관계 |
|---|---|
| [D-1038](D-1038-scheduled-publish-merge-review-gate-append-only-and-urgent-lane.md)의 review-gate 부분 | 대체한다. review-gate와 review-gate-recheck를 지운다. |
| [D-1061](D-1061-records-fragments-merge-queue.md) 기록 봇 | 개정한다. main push 트리거를 빼고 하루 2회와 수동 실행만 남긴다. |
| [D-1067](D-1067-step-back-check-on-pull-requests.md) step-back | 지킨다. 보고는 `tools/pr_land.py`가 착지 때 계속 출력한다. PR 워크플로의 보고 단계만 review-gate와 함께 빠진다. |
| [D-584](D-584-tests-never-run-on-operator-laptop.md) 원격 시험 | 3항에서 개정한다. |
| D-427·D-429·D-430 | 지킨다. 안전 경로·Safety-Review·`ci-result`·Merge Queue는 그대로다. |

### Context

2026-11-29 프로젝트가 끝나 저장소를 rosy-robo 조직으로 옮겼다. 개발자는 사용자 한 명과 AI 에이전트다(30일 커밋의 97.7%가 한 계정). review-gate는 "다른 사람이 최근 바꾼 파일과 겹치면 작성자가 아닌 사람의 승인"을 요구한다. 승인할 두 번째 사람이 없으니 이 검사는 막기만 하고 지키는 것이 없다. review-gate-recheck는 최근 실행의 절반을 차지했다. 기록 봇은 main push마다 PR을 열어 대기열 통행을 늘렸다. 구조 보고서: `Rosy/docs/workspace-records/2026-11-29/structure-report.md`(저장소 밖).

### Decision

1. 필수 검사는 `ci-result` 하나로 한다. `.github/workflows/review-gate.yml`, `review-gate-recheck.yml`, `.github/review-gate.sh`와 그 시험을 지운다. 규칙 세트 `main-protection`에서 `review-gate`를 뺀다.
2. 기록 봇(`refresh-generated-docs.yml`)은 하루 2회(03:00·15:00 UTC)와 수동 실행만 돈다.
3. (다음 PR) 원격 시험은 하드웨어·GPU·브라우저처럼 CI가 돌릴 수 없는 시험에만 필수로 남긴다. 나머지는 CI의 `ci-result`를 착지 증거로 인정한다.

PR 단계 ci는 줄이지 않는다. D-1059(`ROSY_QUEUE_DELTA`)와 D-1064(`ROSY_PUSH_SAME`)가 이미 대기열과 main push에서 같은 트리를 다시 돌리지 않는다. 브라우저 시험(D-1066)도 PR 실행에만 실린다.

### Consequences

- 승인 없이 PR이 대기열에 들어간다. 검토는 착지 전 에이전트 자기 검토(D-1052)와 CI가 맡는다.
- 두 번째 개발자가 생기면 이 ADR을 대체해 review-gate를 되살린다. 스크립트는 git 이력에 있다.
- 기록 조각은 최대 12시간 합쳐지지 않고 쌓일 수 있다. 조각 방식이라 충돌은 생기지 않는다.
