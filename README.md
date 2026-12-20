# Korean Stock & DART Analyzer (Raspberry Pi Friendly)

장 마감 후 국내 상장사(KOSPI/KOSDAQ)의 **수정주가 시세**와 **금감원 OpenDART 재무제표·공시**를 로컬 SQLite DB에 수집·분석하여 성장주와 급락주(낙폭과대)를 발굴하는 개인용 분석 도구입니다.

## 프로젝트 구조

```text
stock/
├── .env.example              # 환경변수 템플릿
├── requirements.txt          # Python 의존성
├── data/                     # SQLite DB 저장 위치 (stock.db)
└── src/
    ├── config.py             # 설정 로더
    ├── db/
    │   ├── connection.py     # SQLite 연결 (WAL 모드, 라즈베리파이 최적화)
    │   └── schema.py         # 테이블 스키마 정의
    └── collector/
        ├── krx_prices.py     # KRX 종목 마스터 및 수정주가 수집기
        ├── dart_client.py    # OpenDART corpCode / 재무제표 / 공시 수집기
        └── cli.py            # 수집기 CLI 진입점
```

## 설치 및 설정

```bash
# 1. 가상환경 생성 및 패키지 설치
python -m venv .venv

# Windows (PowerShell)
.venv\Scripts\pip install -r requirements.txt

# Linux / Raspberry Pi
.venv/bin/pip install -r requirements.txt

# 2. 환경변수 파일 생성
cp .env.example .env
# .env 파일에 API_K_DART 인증키 입력 (https://opendart.fss.or.kr/ 발급)
```

## Phase 1 CLI 사용법

```bash
# 1) DB 초기화
.venv/bin/python -m src.collector.cli init-db

# 2) KRX 전 종목 마스터 동기화 (KOSPI/KOSDAQ)
.venv/bin/python -m src.collector.cli sync-stocks

# 3) 수정주가 수집 (샘플 테스트)
.venv/bin/python -m src.collector.cli sync-prices --codes 005930 000660 035420 --days 60

# 4) 수정주가 전체 수집 (최초 1회 백필 후에는 자동으로 증분 수집 + 액면분할 감지)
.venv/bin/python -m src.collector.cli sync-prices

# 5) DART 고유번호(corp_code) 매핑 (API_K_DART 필요)
.venv/bin/python -m src.collector.cli sync-dart-corps

# 6) DART 재무제표 일괄 수집 (예: 2025년 사업보고서)
.venv/bin/python -m src.collector.cli sync-financials --year 2025 --reprt 11011

# 7) DART 최근 공시 수집 및 위험/호재 자동 태깅
.venv/bin/python -m src.collector.cli sync-disclosures --days 7
```

> **면책**: KRX 및 금감원 OpenDART 공식 데이터 기준이며 투자 조언이 아닙니다.
