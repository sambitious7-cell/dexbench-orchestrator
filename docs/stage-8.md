# 단계 8 설계 메모: Isaac Sim 리플레이와 영상

목표: 실행기 기록으로 그린 장면을 Isaac Sim에서 렌더해 영상의 한쪽 화면으로 쓰고, 콘솔 녹화와 같은 가상 시각 t로 맞춥니다. 먼저 5초 분량(S5 18.5~23.5초)으로 1 time code = 0.1초가 렌더된 프레임까지 지켜지는지 확인했습니다. Isaac Sim은 Win11 노트북에서 영상용 보기 도구로만 씁니다.

## 먼저 고친 것 (단계 7 두 번째 리뷰)

- **기준 시각(since):** 감사기가 판정마다 쓸 수 있는 관측의 최소 시각을 실행기 기록으로 다시 계산합니다(D-54). 15개 시나리오의 판단 모두에서 기록된 since와 정확히 같습니다.
- **링크 판정:** 감사기가 하트비트 도착과 링크 규칙을 따로 다시 돌려 HB_MISS·LINK와 시각까지 비교합니다(D-55).
- 두 검사와 변조 테스트는 [`stage-6.md`](stage-6.md) "두 번째 리뷰 반영"에 있습니다.
- **화면 구분:** 콘솔 머리글에 지금 보는 화면을 적습니다. 운영 탭은 "운영 화면 · 상위 시스템이 받은 응답·관측과 판단", 감사 탭은 "감사 화면 · 실행 후 · 실행기의 숨은 상태 포함"이고, 감사 탭에서는 머리글과 본문 가장자리에 주황 띠가 붙습니다. 녹화용(`clean=1`)에서는 시나리오 설명도 숨깁니다. 영상에서 감사 화면의 숨은 상태가 운영 화면의 관측·판단과 섞여 보이지 않게 하려는 것입니다.
- **"읽기 전용"의 뜻:** 화면에서 판단 로직과 작업 정의를 바꾸지 않고, 실행·테스트 버튼은 기존 명령을 실행하는 편의 기능입니다([`stage-7.md`](stage-7.md)). 머리글의 "읽기 전용" 표시에도 같은 설명을 붙였습니다.

## 두 파일: 데이터와 보기 (D-56)

`python -m fleet usd runs/<시나리오> --start <초> --end <초>`가 실행 폴더에 두 파일을 씁니다.

| 파일 | time codes per second | 내용 |
|---|---|---|
| `replay.usda` | 10 (time code = 틱) | 실행 전체. truth.jsonl과 `fleet/replay/layout.toml`로 그린 장면과 시간 샘플 |
| `replay_view_<시작>-<끝>.usda` | 30 | 데이터를 sublayer로 두고, 시작·끝 time code(시작 × 30, 끝 × 30)와 카메라를 정함 |

- Isaac Sim에서는 보기 파일을 엽니다. USD가 sublayer를 비율대로 다시 맞추므로 보기 time code n은 t = n / 30초입니다(`tools/usd_timing_probe.py`: 10 tcps 레이어의 샘플 0, 50이 30 tcps 루트에서 0, 150).
- 보기 파일을 따로 두는 이유: Movie Capture는 캡처 fps에 맞춰 타임라인의 time codes per second를 바꿉니다. 데이터 파일을 바로 열고 30 fps로 캡처하면 애니메이션이 3배 빨라집니다.
- 생성기(`fleet/replay/`)는 표준 라이브러리만 쓰고, 숨은 상태는 감사기의 재구성(`fleet.audit.hidden`)으로 읽습니다. 상위 시스템, 실행기, 조립 지점, 콘솔은 import하지 않습니다(경계 테스트).

## 장면: 실행기의 실제 상태만

- 셀 4개(2×2, 위가 RT·LG, 아래가 MF·HT), 로봇 몸체, 손, 물체, 링크 램프, 가림 막, 장애 표시, 원격 조작 표시, 위쪽의 7-세그먼트 시계(t, 0.1초 단위).
- 손은 스킬마다 접근(30 %) 동안 대상 앵커로 가서 작업(40 %) 동안 머물고 후퇴(30 %) 동안 돌아옵니다(운반은 목적지에 둠). 물체는 놓인 앵커에 있거나 손을 따라갑니다.
- 링크 램프는 실행기가 실제로 끊은 동안 빨강, 그 밖에는 초록입니다. 상위 시스템이 판단한 DOWN이 아닙니다.
- 그리지 않는 것: 상위 시스템의 판정·조치·함대 판단. 그것은 콘솔의 운영 화면에만 있습니다. 그래서 영상에서 이 화면에는 "실행기 리플레이 (실행 후, 실제 상태)"라고 붙입니다.

## 확인 세 가지 (5초 스모크 테스트)

| # | 도구 | 확인하는 것 | S5 18.5~23.5초 결과 |
|---|---|---|---|
| 1 | `tools/usd_check.py` (Isaac Sim의 USD, Kit 없이) | 데이터 10 tcps·실행 전체, 보기 30 tcps. 보기 time code마다 시계 세그먼트의 가시성으로 읽은 t = floor(10 t) / 10. 링크 램프가 실제 단절 경계에서 바뀜. 손이 움직임 | time code 555~705(151개) 모두 맞음, 램프 경계 4곳 맞음, 네 대 손 이동, prim 237개 |
| 2 | `tools/isaac_render.py` (Movie Capture와 같은 `omni.kit.capture.viewport`, 헤드리스) | 카메라 `/World/Camera`, 범위 초 단위, 30 fps, 패스 트레이싱 16 spp, 1280×720로 렌더 | 150프레임 `frame.0555`~`frame.0704`, 렌더 60~68초(RTX PRO 2000 Blackwell 노트북 GPU, 프레임당 약 0.4초). `--mp4`면 `frame.mp4`(150프레임, 5.0초) |
| 3 | `tools/frames_check.py` (렌더된 PNG) | 프레임 번호 n = 보기 time code이므로 t = n / 30초. 시계 세그먼트마다 카메라로 투영한 화소의 밝기로 t를 읽어 floor(10 t) / 10과 비교. 링크 램프 색을 truth.jsonl의 실제 링크와 비교. 앞 프레임과 같은 이미지가 없는지 | 150프레임 모두 자기 t를 보임, 램프 600회 비교 모두 맞음(MF 빨강 585~704 = 19.5초부터), 같은 이미지 없음. 같은 설정으로 세 번 렌더해 세 번 모두 같은 결과 |

판독이 틀리면 `tools/frames_mark.py <프레임.png> <출력.png>`로 그 프레임의 시계 부분을 3배로 잘라 판독 위치를 표시해 봅니다(아래 "스모크 테스트에서 찾은 것" 4번을 이것으로 찾았습니다).

이 창에서 보이는 사건(truth.jsonl): 19.2초 MF 마지막 나사 체결 시작, 19.5초 MF 링크 실제 단절(램프 빨강), 20.4초 MF 팔이 나사를 가림(가림 막), 20.7초 HT 접시 더미 집기 시작, 23.2초 MF 체결 완료(응답은 단절로 유실).

## 스모크 테스트에서 찾은 것

1. **한 장만 찍힘:** `capture_every_Nth_frames`의 기본값 -1은 한 프레임만 찍습니다. 1로 둡니다.
2. **처음 프레임들이 같은 이미지:** 첫 렌더에서 RTX가 셰이더를 준비하는 동안 쌓인 캡처가 모두 나중의 같은 이미지로 저장됐습니다(150장 중 55장). 캡처 전에 시작 시각에서 300번 갱신하고(`--warmup`), 창 앞 30프레임을 버리는 preroll을 둡니다.
3. **프레임 번호:** Movie Capture는 `<이름>_frames/<이름>.NNNN.png`에 보기 time code로 번호를 붙입니다(18.5~23.5초 → 0555~0704). 그래서 번호만으로 t를 압니다.
4. **RTX Real-Time의 시간 누적:** 실시간 렌더러는 앞 프레임의 결과를 이어 씁니다. 숨겨진 시계 세그먼트가 여러 프레임에 걸쳐 흐려지며 남아, 한 틱 내내 앞의 t를 보이는 프레임이 있었습니다(기본 설정 150장 중 37장, 프레임마다 갱신 20번으로 늘려도 24장). 패스 트레이싱은 프레임마다 처음부터 누적하므로 프레임이 자기 time code에만 달려 있고, 150장 중 0장입니다. 그래서 기본 설정을 패스 트레이싱 16 spp로 바꿨습니다(D-58, `--preset rt`로 이전 방식). 같은 문제가 링크 램프에는 드러나지 않았는데, 램프는 색을 크게 바꾸고 판독은 빨강·초록 중 큰 쪽만 보기 때문입니다.
5. **mp4:** `--mp4`는 같은 PNG를 `omni.videoencoding`으로 묶습니다. 프레임 PNG가 남으므로 영상에 들어간 프레임을 그대로 `frames_check`로 확인할 수 있습니다.

## 영상 만드는 순서 (D-57)

같은 로그를 두 화면이 가상 시각으로 재생하므로, 따로 녹화해 편집에서 t로 맞춥니다.

1. **리플레이 렌더 (Win11 노트북):** `python -m fleet usd runs/s5_concurrent --start A --end B` 뒤 `C:\isaacsim\python.bat tools\isaac_render.py runs\s5_concurrent\replay_view_A-B.usda --mp4`, 그리고 `frames_check`. 1분 분량은 1800프레임이라 약 12분 걸립니다.
   - GUI로 할 때: Isaac Sim에서 File > Open으로 `replay_view_A-B.usda`를 열고 Window > Rendering > Movie Capture. Camera `/World/Camera`, Range를 Seconds로 A~B, FPS 30, 렌더 설정은 "RTX - Interactive (Path Tracing)"에 Path Trace samples per pixel 16. 출력 폴더에 `frames_check`를 똑같이 돌립니다. 첫 프레임이 앞 시각을 보이면 `fleet usd`의 `--start`를 0.1초 앞당긴 보기 파일로 다시 찍고, 편집에서 앞부분을 자릅니다.
2. **콘솔 녹화:** `python -m fleet console` 뒤 브라우저에서 `http://127.0.0.1:8765/?run=s5_concurrent&t=A&speed=1&clean=1`(정지 상태로 열림). 화면 녹화를 시작하고 스페이스로 재생합니다. 감사 탭을 찍을 때는 주황 띠와 "감사 화면 · 실행 후" 표시가 보이게 둡니다.
3. **편집 (Clipchamp):** 두 영상을 나란히 놓고, 콘솔의 t가 정수 초로 바뀌는 프레임과 리플레이 시계가 같은 값을 보이는 프레임을 맞춥니다. 리플레이 쪽 자막은 "실행기 리플레이 (실행 후, 실제 상태)", 콘솔 쪽은 머리글의 화면 표시를 그대로 씁니다. 길게 쓰면 중간에 한 번 더 t를 맞춰 봅니다.

**실시간 연동을 하지 않는 이유:** 두 화면 모두 같은 로그의 결정적 재생이라 편집만으로 프레임 단위까지 맞습니다. 브라우저와 Isaac Sim을 실시간으로 묶으려면 Kit 확장과 통신 코드가 필요하고, 렌더 속도는 장면 부하에 따라 변하고(패스 트레이싱은 프레임당 약 0.4초라 실시간이 아님), 노트북에서 두 창을 동시에 녹화하면 프레임이 빠질 수 있습니다. 평가 대상인 판단·복구와도 무관합니다.

## 한계

- 장면은 도식입니다: 상자·구·원기둥, 로봇 관절 없음, 손은 앵커 사이를 직선으로 움직임. USD에 글자가 없어 셀 이름과 판정은 영상 편집의 자막으로 붙입니다.
- 색은 실행기의 실제 상태만 나타냅니다(램프 = 실제 링크). 판정 결과는 색으로 넣지 않습니다.
- 렌더에는 Isaac Sim이 필요합니다. USD 생성과 테스트(`tests/test_replay.py`)는 표준 라이브러리라 어느 기기에서나 돕니다.
- `frames_check`의 카메라 투영은 X축으로만 돌린 카메라를 가정합니다(`layout.toml`의 `[camera]`를 바꾸면 이 조건을 지켜야 함).

## 직접 확인하는 순서

저장소 루트에서 (`python`은 `.venv`의 Python, Isaac Sim은 `C:\isaacsim`):

1. `python -m fleet run-all` 뒤 `python -m fleet usd runs/s5_concurrent --start 18.5 --end 23.5`.
2. `.\tools\isaac_python.ps1 tools\usd_check.py runs\s5_concurrent\replay_view_18.5-23.5.usda` → 마지막 줄 `OK`.
3. `C:\isaacsim\python.bat tools\isaac_render.py runs\s5_concurrent\replay_view_18.5-23.5.usda --mp4` → `captures\s5_concurrent_18.5-23.5\`에 PNG 150장과 `frame.mp4`. 처음 실행은 셰이더 준비로 몇 분 걸립니다.
4. `C:\isaacsim\python.bat tools\frames_check.py captures\s5_concurrent_18.5-23.5 runs\s5_concurrent` → `OK: every frame shows its own t and the real link state`.
5. `frame.mp4`를 열어 시계가 18.5에서 23.4까지 0.1초씩 가는지, 19.5초에 왼쪽 아래(MF) 램프가 빨강이 되고 20.4초에 가림 막이 나오는지 봅니다.
6. `python -m unittest tests.test_replay tests.test_boundaries -v`: USD 생성과 경계 테스트입니다.
