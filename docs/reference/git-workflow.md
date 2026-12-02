# git으로 일하는 법

- **대상:** 이 저장소에 변경을 넣는 사람(사용자 한 명)과 AI 에이전트 세션.
- **갱신:** 2026-11-29 — 프로젝트 종료 뒤 1인+에이전트 개발로 다시 씀(D-1092). 팀원 길·두 번째 관리자·D-762 단계표를 지웠다. 이전 판은 git 이력에 있다.
- **규칙 원본:** 다르면 ADR이 이긴다 — [D-372](../adr/D-372-topic-branch-names-and-shared-checkout-wip.md)(브랜치 이름), [D-1055](../adr/D-1055-pr-merge-queue-only-merge-path-land-retired.md)(PR과 Merge Queue만), [D-1092](../adr/D-1092-solo-developer-gates.md)(1인 개발 게이트), [D-510](../adr/D-510-union-merge-and-adr-number-reservation.md)(ADR 번호), [D-584](../adr/D-584-tests-never-run-on-operator-laptop.md)(시험 위치), [D-761](../adr/D-761-worktree-gateway-and-prune.md)(워크트리), [D-430](../adr/D-430-safety-as-a-separate-concern.md)(안전 경로).

## 1. 한 장 요약

| 항목 | 규칙 |
|---|---|
| 작업 위치 | `python tools/worktrees.py new <짧은이름> <type>/<topic>`으로 만든 `.worktrees/<짧은이름>`. `main` 체크아웃에서는 작업하지 않는다 |
| 브랜치 이름 | `<type>/<topic>` — `feat` `fix` `refactor` `docs` `uiux` |
| `main`에 넣는 법 | `python tools/pr_land.py`로 주제 PR → 필수 검사 `ci-result` 녹색 → Merge Queue가 병합(D-1055·D-1092) |
| 시험 | 루트 [AGENTS.md](../../AGENTS.md)의 시험 규칙과 D-1092 3항. 노트북에서 pytest를 직접 돌리지 않는다 |
| 검토 | 작성 에이전트의 자기 검토와 CI. 안전 경로는 다른 에이전트의 독립 검토와 `Safety-Review:` trailer(D-430) |
| 승인 | 사용자가 맡긴 범위 안에서 에이전트가 제출한다. 실물 로봇 동작, 비밀값, GitHub 설정 변경은 사용자에게 묻는다 |
| 절차 전문 | [같이 하는 깃](shared-checkout.md) · 루트 [AGENTS.md](../../AGENTS.md) 「같이 하는 깃」 · `.claude/skills/rosy-land-on-main/SKILL.md` |

```mermaid
flowchart LR
    w[".worktrees/주제"] --> c["커밋 · 자기 검토"] --> l["tools/pr_land.py"] --> pr["PR · CI"] --> q["Merge Queue"] --> om["origin/main"]
    om -.->|"git merge origin/main"| w
```

## 2. 저장소에 있는 것과 없는 것

| 무엇 | 어디 | 공개? |
|---|---|---|
| `main`, 주제 브랜치 | `origin` (`github.com/rosy-robo/rosy-platform`) | **전 세계 공개** |
| 진행 중 작업 공간 | `.worktrees/` (gitignore) | 로컬 |
| 보관 태그 `archive/*`, 미커밋 스냅샷 `refs/wip/*` | 로컬 clone에만 | **push 금지** |
| 실제 주소·계정·채운 장치 설정 | gitignored `private/` (예: `private/lab-hosts.json`) | 금지 |
| 서명 키·SSH 키·토큰 | 어디에도 커밋하지 않는다 | 금지 |

- `git push --tags`, `refs/wip` push는 쓰지 않는다. 보관 태그와 wip 스냅샷은 공개 기준(D-226)으로 검토된 적이 없다. 목록과 되살리기는 [held-branches.md](held-branches.md).
- 문서에는 실제 IP 대신 `<robot-ip>`처럼 쓴다. push 전에 `git diff`를 직접 본다.

## 3. 작업에서 병합까지

1. **같은 주제를 먼저 찾는다.** 열린 이슈·PR(`gh issue list --search <주제>`, `gh pr list --search <주제>`)과 워크트리(`python tools/worktrees.py status`)를 본다. `worktrees.py new`도 gh가 있으면 주제가 맞는 열린 이슈·PR을 보여 준다(막지는 않는다). 같은 주제가 있으면 그 작업을 이어받는다(`adopt`). 이슈를 맡을 때는 이슈에 `작업 중: <도구>/<세션> <UTC 시각>` 댓글을 먼저 단다. 먼저 단 쪽이 맡고, 24시간 동안 PR이 없으면 다른 세션이 이어받아도 된다.
2. **워크트리를 만든다.** 상한은 main 포함 15개(D-886). 병합 뒤 `python tools/worktrees.py prune --apply`가 정리한다(D-1070).
3. **읽고 고친다.** 바꿀 경로의 `AGENTS.md`, 관련 ADR, [README 「핵심 계약」](../../README.md#핵심-계약)을 먼저 읽는다.
4. **자기 경로만 커밋한다.** `git add <파일>`. `git add -A`·`.` 금지. 공유 체크아웃에서 `--amend`, `rebase`, `reset --hard`, `stash` 금지.
5. **번호는 도구로 선점한다.** `python tools/harness/adr_reserve.py next "<주제>"`, `python tools/harness/api_reserve.py next "<주제>"`.
6. **자기 검토 후 제출한다.** `python tools/pr_land.py --dry-run`으로 계획을 본 뒤 `python tools/pr_land.py`. 15파일 초과나 FULL 등급이면 먼저 나눌 수 있는지 본다.
7. **CI와 큐를 확인한다.** `python tools/merge_queue.py status <PR>`. `DIRTY`면 워크트리에서 `git merge origin/main`(rebase·force-push 금지), `BEHIND`만이면 큐에 맡긴다.

## 4. 커밋과 기록 규칙

| 규칙 | 이유 · 근거 |
|---|---|
| 한 브랜치 = 한 주제, 한 PR = 한 과제 | 되돌리기 단위. D-372 |
| 메시지는 `type(scope): 요약` — 예: `fix(fleet): …`, `docs(adr): …` | 이력에서 영역별로 찾는다 |
| `concern: safety` 경로(`tools/harness/platform_parts.yaml`)를 바꾸는 커밋에 `Safety-Review: <검토자> <근거>` trailer | `pr_land.py`, pre-push, CI `scope` 잡이 검사. D-430 §5 |
| force-push 금지 | 큐와 다른 세션의 작업이 깨진다 |
| `STATUS.md`, 모듈 `index.md`는 손으로 고치지 않는다 | 생성물. 모듈 `progress.md`·`logs.md`를 고치고 `generate` |
| ADR은 append-only. 대체할 때는 `Superseded`로 표시하고 새 번호 | ADR 파일과 ADR Log 행은 한 커밋 |
| 작업 기록은 `python tools/new_record.py log ...` 조각으로 | 기록 봇이 하루 2회 합친다(D-1092) |
| 날짜 증거는 `docs/validation/<topic>-<YYYY-MM-DD>/` | D-226 문서 배치 |
| 실물 로봇을 움직이기 전에 사용자에게 묻는다 | 기본은 시뮬레이션 |

## 5. 이슈와 라벨

- 할 일은 GitHub 이슈로 남긴다(양식 `task.yml`·`bug.yml`). 이슈 없는 작은 PR도 된다.
- 이슈를 끝내는 PR은 본문에 `Closes #n`을 쓴다. Merge Queue가 병합하면 이슈가 닫힌다. 줄이 없으면 `pr_land.py`가 알려 주기만 한다.
- 라벨은 기본 라벨(`bug`·`enhancement`·`documentation`)과 [`.github/labels.yml`](../../.github/labels.yml)의 `safety`·`blocked`·`area:*`만 쓴다. 새 라벨은 이 파일에 먼저 적는다.
- 마일스톤은 지금 단계 하나만 연다. Projects 보드는 열린 이슈가 15개를 넘으면 그때 만든다.

**다른 호스팅으로 옮길 때 잃지 않게 (지금은 GitHub만 쓴다).** 규칙·절차·결정은 저장소 안(`AGENTS.md`, `docs/`, ADR, 양식, `.github/labels.yml`)에 둔다. 시험 로직은 `tools/` 스크립트에 두고 워크플로 YAML은 부르기만 한다. `gh` 호출은 `tools/pr_land.py`·`tools/merge_queue.py`·`tools/worktrees.py`처럼 정해진 도구에만 둔다. 라벨·보드·규칙 세트·Merge Queue 설정은 저장소 밖이라 따라오지 않으므로, 판단 근거를 그 안에만 두지 않는다. 이슈를 보관하려면 `gh issue list --state all --json number,title,body,labels,comments > <ROSY_SCRATCH 경로>`로 내보낸다.

## 6. 막혔을 때

| 증상 | 원인 → 해결 |
|---|---|
| `main`에 push 거절 | 정상 — PR로 |
| pre-push가 `no python interpreter with PyYAML` | venv 꺼진 터미널 → venv 켜고 다시 |
| `generated records are regenerated but uncommitted` | `rosy_harness.py generate`가 바꾼 파일을 커밋 |
| 내가 안 건드린 시험이 실패 | `python test/known_failures.py <run.txt>`. `NEW`는 main에서 재현하기 전까지 브랜치 실패로 다룬다 |
| PR이 `DIRTY`·`CONFLICTING` | 워크트리에서 `git merge origin/main`, 충돌은 `resolve-merge-conflicts` 스킬로 덩어리마다(D-1067) |
| ADR 번호 충돌 | `adr_reserve.py next`로 다시 받고, 버린 번호는 `tools/harness/adr_gaps.txt`에 |

관련 교훈: [오래된 브랜치 충돌을 풀기 전에 대체 여부 확인](../solutions/workflow-issues/check-supersession-before-resolving-stale-branch-conflicts-2026-10-13.md) · [ADR 번호가 세션끼리 충돌한다](../solutions/workflow-issues/adr-numbers-collide-between-concurrent-sessions-2026-09-25.md)
