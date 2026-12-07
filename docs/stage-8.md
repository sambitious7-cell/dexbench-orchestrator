# 단계 8 설계 메모: Isaac Sim 리플레이와 영상

목표: 실행기 기록으로 그린 장면을 Isaac Sim에서 렌더해 영상의 한쪽 화면으로 쓰고, 콘솔 녹화와 같은 가상 시각 t로 맞춥니다. 먼저 5초 분량(S5 18.5~23.5초)으로 1 time code = 0.1초가 렌더된 프레임까지 지켜지는지 확인했습니다. Isaac Sim은 Win11 노트북에서 영상용 보기 도구로만 씁니다.

## 먼저 고친 것 (단계 7 두 번째 리뷰)

- **기준 시각(since):** 사후 검증기가 판정마다 쓸 수 있는 관측의 최소 시각을 실행기 기록으로 다시 계산합니다(D-54). 15개 시나리오의 판단 모두에서 기록된 since와 정확히 같습니다.
- **링크 판정:** 사후 검증기가 하트비트 도착과 링크 규칙을 따로 다시 돌려 HB_MISS·LINK와 시각까지 비교합니다(D-55).
- 두 검사와 변조 테스트는 [`stage-6.md`](stage-6.md) "두 번째 리뷰 반영"에 있습니다.
- **화면 구분:** 콘솔 머리글에 지금 보는 화면을 적습니다. 운영 탭은 "운영 화면 · 상위 시스템의 관측과 판단", 사후 검증 탭은 "사후 검증 화면 · 실행기의 실제 상태 포함"이고, 사후 검증 탭에서는 머리글과 본문 가장자리에 주황 띠가 붙습니다. 녹화용(`clean=1`)에서는 시나리오 설명도 숨깁니다. 영상에서 사후 검증 화면의 실제 상태가 운영 화면의 관측·판단과 섞여 보이지 않게 하려는 것입니다.
- **"기록 재생"의 뜻:** 화면에서 판단 로직과 작업 정의를 바꾸지 않고, 실행·테스트 버튼은 기존 명령을 실행하는 편의 기능입니다([`stage-7.md`](stage-7.md)). 머리글의 "기록 재생" 표시에도 같은 설명을 붙였습니다.

## 두 파일: 데이터와 보기 (D-56)

`python -m fleet usd runs/<시나리오> --start <초> --end <초>`가 실행 폴더에 두 파일을 씁니다.

| 파일 | time codes per second | 내용 |
|---|---|---|
| `replay.usda` | 10 (time code = 틱) | 실행 전체. truth.jsonl과 `fleet/replay/layout.toml`로 그린 장면과 시간 샘플 |
| `replay_view_<시작>-<끝>.usda` | 30 | 데이터를 sublayer로 두고, 시작·끝 time code(시작 × 30, 끝 × 30)와 카메라를 정함 |

- Isaac Sim에서는 보기 파일을 엽니다. USD가 sublayer를 비율대로 다시 맞추므로 보기 time code n은 t = n / 30초입니다(`tools/usd_timing_probe.py`: 10 tcps 레이어의 샘플 0, 50이 30 tcps 루트에서 0, 150).
- 보기 파일을 따로 두는 이유: Movie Capture는 캡처 fps에 맞춰 타임라인의 time codes per second를 바꿉니다. 데이터 파일을 바로 열고 30 fps로 캡처하면 애니메이션이 3배 빨라집니다.
- 생성기(`fleet/replay/`)는 표준 라이브러리만 쓰고, 실제 상태는 사후 검증기의 재구성(`fleet.audit.hidden`)으로 읽습니다. 상위 시스템, 실행기, 조립 지점, 콘솔은 import하지 않습니다(경계 테스트).

## 장면: 실행기의 실제 상태만

- 셀 4개(2×2, 위가 RT·LG, 아래가 MF·HT), 로봇 몸체, 손, 물체, 링크 램프, 가림 막, 장애 표시, 원격 조작 표시, 위쪽의 7-세그먼트 시계(t, 0.1초 단위).
- 손은 스킬마다 접근(30 %) 동안 대상 앵커로 가서 작업(40 %) 동안 머물고 후퇴(30 %) 동안 돌아옵니다(운반은 목적지에 둠). 물체는 놓인 앵커에 있거나 손을 따라갑니다.
- 링크 램프는 실행기가 실제로 끊은 동안 빨강, 그 밖에는 초록입니다. 상위 시스템이 판단한 DOWN이 아닙니다.
- 그리지 않는 것: 상위 시스템의 판정·조치·네 도메인 판단. 그것은 콘솔의 운영 화면에만 있습니다. 그래서 영상에서 이 화면에는 "실행기 리플레이 (실행 후, 실제 상태)"라고 붙입니다.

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
2. **콘솔 녹화:** `python -m fleet console` 뒤 브라우저에서 `http://127.0.0.1:8765/?run=s5_concurrent&t=A&speed=1&clean=1`(정지 상태로 열림). 화면 녹화를 시작하고 스페이스로 재생합니다. 사후 검증 탭을 찍을 때는 주황 띠와 "사후 검증 화면" 표시가 보이게 둡니다.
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

## DexBench 방 안의 리플레이 (D-59)

도식 장면만으로는 DexBench 영상과 격차가 커서, 같은 리플레이를 DexBench의 네 방 안에 그립니다. 방은 배경일 뿐이고, 움직이는 것(손, 물체, 링크 램프, 가림, 장애, 원격 조작, 시계)은 지금처럼 실행기 기록(`truth.jsonl`)에서 나옵니다.

### 자산 받기
- **출처:** Hugging Face 공개 데이터셋 `RLWRLD/DexBench-assets`. 로그인은 필요 없습니다. 버전은 DexBench 클론의 `reproducibility/assets.lock.json`이 고정한 리비전(`4302f73…`)입니다.
- **명령:** `<dexbench>`는 DexBench를 clone한 폴더입니다(`git clone https://github.com/RLWRLD/DexBench`, 서브모듈 불필요). 그 안에 `huggingface_hub`만 깐 가상환경을 따로 두고 실행합니다.
  ```
  python -m venv <dexbench>\.venv
  <dexbench>\.venv\Scripts\python.exe -m pip install huggingface_hub
  <dexbench>\.venv\Scripts\python.exe tools\dexbench_assets.py --dexbench <dexbench> e1_retail e2_logistics e3_manufacturing e4_hotel_fb --package gondola_fc --package produce_display_fc --package fridge_minifit_fc --package tote_fc --package shopping_cart_fc --package shopping_basket_fc --include "embodiments/simready/rby1m_wujihand2_beta2/**"
  ```
- **받는 것:** `scripts/download_assets.sh --include`와 같습니다. 공통 작은 파일(장면 보기 파일, 색인, 문서)과 네 환경의 `env/<환경>/**`, 장면 보기 파일이 참조하는 `object_library` 패키지, 리테일 방에 DexBench가 코드로 놓는 설비 6종, 로봇 모델(RB-Y1m + Wuji Hand2, 68 MB)을 받고, DexBench 코드로 파일마다 크기와 SHA-256을 영수증과 비교합니다. 이 노트북에서 1,491개 파일, 1.24 GB였고 검사 OK였습니다.
- **경로:** `<dexbench>\assets\`. DexBench 저장소의 git이 제외하는 폴더이고, 우리 저장소에는 아무것도 복사하지 않습니다. 라이선스 문서는 같은 폴더의 `README.md`, `ASSET_LIST.md`, `Asset_Rights.md`입니다.

### 만들기
```
python -m fleet usd runs/s5_concurrent --start 18.5 --end 23.5 --dexbench <dexbench>\assets
```
`runs\s5_concurrent\dexbench\`에 세 파일이 생깁니다.

| 파일 | 내용 |
|---|---|
| `replay.usda` | 지금과 같은 생성기로 그린 데이터(10 time codes/s). 로봇마다 칸을 그 방에 놓고, 로봇이 서는 자리와 방향, 앵커 위치는 `fleet/replay/dexbench.toml`. 우리 바닥과 받침대는 그리지 않음 |
| `rooms.usda` | 네 방을 DexBench 자산 폴더에서 절대 경로로 참조, 2×2 배치, 벽·천장·벽 장식 숨김, 물리 강체 3개 정지, 리테일 설비 14개 |
| `replay_view_18.5-23.5.usda` | Isaac Sim에서 여는 파일. 두 레이어를 sublayer로 두고 30 time codes/s, 처음 카메라는 `/World/Camera`(네 방 전체) |

카메라는 `/World/Camera`(네 방 전체), `/World/CloseMF`(제조 작업대), `/World/CloseHT`(연회장 원탁)입니다.

### 방마다

| 로봇 | 방 (크기) | 로봇이 서는 곳 | 앵커를 둔 설비 | 숨긴 것 |
|---|---|---|---|---|
| RT | E1 리테일 매장 (4.0 × 3.0 m) | 매장 가운데, 냉장고 쪽 | 열린 냉장고, 카트 위 바구니, 토트 더미, 곤돌라, 농산물 진열대 | 벽 5개, 천장, 천장 등·트랙·간판·띠 |
| LG | E2 물류 센터 (6.0 × 4.0 m) | 케이지 앞, 케이지 쪽 | 소포 케이지, 컨베이어, 분류대와 토트 | 벽 4개, 천장, 천장 보, 셔터, DexBench가 숨기는 벽 장식 목록 |
| MF | E3 제조 조립 라인 (5.0 × 4.0 m) | DexBench의 `A_bench`, 작업대 쪽 | 지그 판의 나사 4개, 공급 트레이, 너트 트레이, 작업대 양 끝 | 벽 4개, 천장, 벽에 붙은 소품, 드라이버 스탠드(우리 드라이버와 겹침) |
| HT | E4 호텔 연회장 (4.0 × 3.0 m) | DexBench의 `A_h1`, 원탁 쪽 | 원탁 두 곳, 서빙 카트 위 세 곳, 콘솔 | 벽 4개, 천장, 샹들리에, 벽면 장식, 그림 |

로봇마다 앵커는 서는 곳에서 1.5 m 안에 있습니다. 앵커 이름은 `layout.toml`과 같아서, 모든 시나리오를 이 배치로 그릴 수 있습니다(테스트).

### 확인 (S5 18.5~23.5초)
- **USD:** `.\tools\isaac_python.ps1 tools\usd_check.py runs\s5_concurrent\dexbench\replay_view_18.5-23.5.usda` → 레이어 67개(로봇 모델 4개 포함), 자산 853개, 빠진 참조 0(Kit이 찾는 기본 재질 `OmniPBR.mdl` 제외), 시계 151 time code와 램프·손 확인 OK.
- **렌더:** `C:\isaacsim\python.bat tools\isaac_render.py runs\s5_concurrent\dexbench\replay_view_18.5-23.5.usda --mp4 --out captures\dexbench_18.5-23.5` → 150프레임 77초(프레임당 0.5초), GPU 메모리 최대 5.5~5.9 GB(8 GB 중). 클로즈업은 `--camera /World/CloseMF`(또는 `CloseHT`)를 붙이고, 각각 약 80초입니다.
- **프레임:** `C:\isaacsim\python.bat tools\frames_check.py captures\dexbench_18.5-23.5 runs\s5_concurrent --dexbench` → 150프레임 모두 자기 t를 보이고, 램프 600회 비교가 실제 링크와 같음(MF 빨강 585~704 = 19.5초부터).

### Isaac Sim에서 보기
`runs\s5_concurrent\dexbench\replay_view_18.5-23.5.usda`를 File > Open으로 엽니다. 네 방 전체로 열리고, 뷰포트 왼쪽 위 카메라 메뉴에서 `CloseMF`, `CloseHT`를 고르면 클로즈업입니다. 처음 열 때는 재질과 텍스처를 읽느라 1~2분 걸립니다. 실행 전체는 `--start`와 `--end`를 빼고 만들면 됩니다(`replay_view_0.0-86.6.usda`).

### 로봇 모양 (D-61)
- **모델:** 우리 캡슐 몸체와 머리 대신 DexBench의 로봇 모델(`embodiments/simready/rby1m_wujihand2_beta2/v0.5.0/rby1m_wujihand2_beta2.usd`, 키 1.58 m)을 방마다 로봇이 서는 자리에 세웁니다. 모델은 +x를 보므로 우리 yaw에 90도를 더해 돌립니다.
- **자세:** 관절은 기본 자세(팔을 내린 자세) 그대로이고 움직이지 않습니다. 손 표시(노란 공)는 쉴 때 모델의 오른손 자리(높이 0.70 m)에 있고, 일할 때 오른쪽 어깨(높이 1.39 m)에서 뻗는 작은 공 세 개(팔 표시)와 함께 대상까지 갑니다.
- **물리:** 모델은 PhysX로 움직이는 관절 로봇이라, 관절 81개와 관절 루트가 든 `joints`와 카메라 `render_cam`을 끄고(active = false), 강체 81개를 모두 멈춘 강체로 바꿉니다(`physics:rigidBodyEnabled = false`). Isaac Sim에서 ▶를 눌러 2초 재생해도 로봇 링크 16곳이 0 mm 움직였고 PhysX 오류는 없었습니다.
- **메모리:** 모델의 메시는 USD 인스턴스(162개)라 네 대가 한 벌을 나눠 씁니다. 로봇을 넣은 전체 화면 렌더의 GPU 메모리 최대는 5.5 GB로, 넣기 전(5.9 GB)과 차이가 측정 오차 안이었습니다.

### PhysX 오류: 컨베이어 롤러 관절
물류 방의 컨베이어 롤러 2개는 물리 강체라, ▶를 누르면 움직이지 않도록 멈춘 강체로 바꿨습니다. 그러면 두 롤러를 잇는 관절이 "멈춘 물체끼리는 관절을 만들 수 없다"(`CreateJoint - cannot create a joint between static bodies`)는 오류를 Isaac Sim 화면에 띄웠습니다. 관절 2개도 끄면(`physics:jointEnabled = false`) 오류가 사라집니다. 끄지 않은 사본으로는 같은 오류 2개가 다시 나오는 것까지 확인했습니다. 렌더 결과에는 영향이 없었지만, 화면 녹화에 경고 창이 찍히므로 고쳤습니다.

### 한계
- 로봇은 방마다 한 자리에 서서 움직이지 않고, 손은 앵커 사이를 직선으로 갑니다. DexBench처럼 작업마다 자리를 옮기려면 시간에 따라 움직이는 로봇 위치가 리플레이에 필요합니다.
- 로봇 모델의 관절은 움직이지 않습니다. 팔을 실제로 뻗게 하려면 관절 66개(바퀴 4, 몸통 6, 팔 7×2, 손가락 20×2, 머리 2)의 역기구학이 필요합니다.
- 리테일 냉장고 두 대는 DexBench에서 하나는 열리고 하나는 닫혀 있지만, 여기서는 기본 상태로 둡니다.
- 방 자산은 이 노트북의 경로를 참조합니다. 다른 기기에서는 자산을 받은 뒤 `--dexbench`에 그 경로를 주고 다시 만듭니다.
- 영상에는 DexBench 자산의 출처(CC BY 4.0, `ASSET_LIST.md`)를 표기합니다.
