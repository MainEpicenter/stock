# 프로젝트 파일 구조 및 라즈베리파이(`~/work/stock`) 실행 가이드

## 1. 파일 구조

```text
~/work/stock/
├── .env.example                      # 환경변수 템플릿 (API_K_DART, DB_PATH 등)
├── .env                              # 실제 환경변수 (git 제외, setup_pi.sh에서 자동 복사)
├── .gitignore                        # Git 제외 목록 (.venv, data/*.db, logs/, .env)
├── requirements.txt                  # Python 의존성 목록
├── README.md                         # 프로젝트 개요 및 CLI 명령어
├── PROJECT_STRUCTURE.md              # 현재 문서 (파일 구조 + 라즈베리파이 배포 가이드)
├── data/
│   ├── stock.db                      # SQLite DB (WAL + WITHOUT ROWID + INTEGER 최적화, 한·미 통합 정제·분석용)
│   ├── raw_dart.db                   # OpenDART 원본 JSON zlib 압축 보관 DB (재파싱용, ~15~25MB)
│   └── raw_sec.db                    # 미국 SEC EDGAR companyfacts 원본 zlib 압축 보관 DB (재파싱용, ~15~25MB)
├── logs/
│   ├── backfill_10y_YYYYMMDD_*.log   # 한국 10년 주가 백필 실행 로그
│   ├── dart_10y_YYYYMMDD_*.log       # DART 10년 원본 수집 및 파싱 로그
│   ├── us_sp500_ndx100_10y_*.log     # 미국 10년 주가 + SEC 수집/파싱 로그
│   └── daily_sync_YYYYMMDD.log       # 일일 cron 증분 수집 로그
├── scripts/
│   ├── setup_pi.sh                   # 라즈베리파이 초기 환경 구성 (.venv, tmux, ~/.secrets/stock.env 링크)
│   ├── run_backfill_10y_tmux.sh      # 한국 10년 주가 백필을 tmux 세션(stock_backfill)으로 실행
│   ├── run_dart_10y_tmux.sh          # DART 10년 원본 수집+파싱을 tmux 세션(dart_backfill)으로 실행
│   ├── run_us_10y_tmux.sh            # 미국 10년 주가+SEC 수집+파싱을 tmux 세션(us_backfill)으로 실행
│   └── run_daily_sync.sh             # 장 마감 후 일일 증분 수집 (cron 등록용)
└── src/
    ├── __init__.py
    ├── config.py                     # .env 및 경로 설정 로더
    ├── db/
    │   ├── __init__.py
    │   ├── connection.py             # SQLite 연결 관리 (WAL, synchronous=NORMAL, busy_timeout)
    │   └── schema.py                 # 테이블 스키마 (stocks, daily_prices, financials, disclosures, daily_metrics, sync_logs, price_backfill_state)
    └── collector/
        ├── __init__.py
        ├── krx_prices.py             # KRX 종목 마스터 + 10년 백필(이어받기 지원) + 일일 증분(분할 감지)
        ├── dart_client.py            # OpenDART corpCode / 재무제표 / 공시 수집기
        └── cli.py                    # 통합 CLI 진입점
```

---

## 2. 라즈베리파이(`~/work/stock`) 배포 및 `tmux` 실행 절차

### ① Windows PC → 라즈베리파이로 파일 복사
```powershell
# 라즈베리파이 계정이 pi, IP가 192.168.0.100 인 경우 예시
ssh pi@192.168.0.100 "mkdir -p ~/work/stock"
scp -r .env.example .gitignore requirements.txt README.md PROJECT_STRUCTURE.md scripts src pi@192.168.0.100:~/work/stock/
```
*(이미 git 저장소로 올렸다면 라즈베리파이에서 `mkdir -p ~/work && cd ~/work && git clone <repo> stock` 하시면 됩니다.)*

### ② 라즈베리파이 초기 세팅
```bash
cd ~/work/stock
chmod +x scripts/*.sh
./scripts/setup_pi.sh
```

### ③ `tmux`로 10년 주가 백필 실행
```bash
cd ~/work/stock
./scripts/run_backfill_10y_tmux.sh
```
- **진행 화면 들어가기**: `tmux attach -t stock_backfill`
- **백그라운드로 빠져나오기(실행 유지)**: `Ctrl + b` 누른 뒤 `d`
- **중단 후 이어받기**: 라즈베리파이가 재부팅되거나 네트워크가 끊겨도 `./scripts/run_backfill_10y_tmux.sh`를 다시 실행하면 `price_backfill_state` 테이블을 확인해 **이미 완료된 종목은 자동 스킵하고 남은 종목만 이어서 수집**합니다.
- **DB 현황 확인**:
  ```bash
  .venv/bin/python -m src.collector.cli status
  ```

### ④ 백필 완료 후 평일 장 마감 자동 수집 (`cron`)
```bash
crontab -e
```
아래 한 줄 추가 (매주 월~금 오후 4시 30분 자동 실행):
```cron
30 16 * * 1-5 /home/pi/work/stock/scripts/run_daily_sync.sh
```
*(사용자명이 `pi`가 아니면 `/home/<사용자명>/work/stock/scripts/run_daily_sync.sh`로 변경)*
