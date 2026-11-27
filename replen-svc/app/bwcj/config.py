from pathlib import Path
import os

ROOT = Path(__file__).resolve().parents[2]
for line in (ROOT / '.env.bwcj').read_text(encoding='utf-8-sig').splitlines() if (ROOT / '.env.bwcj').exists() else []:
    if '=' in line and not line.lstrip().startswith('#'):
        key, value = line.split('=', 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

DB_NAME = 'BWCJ'
BASE_URL = os.getenv('BWCJ_JEDOX_URL', '').rstrip('/')
USER = os.getenv('BWCJ_JEDOX_USER', '')
PASSWORD = os.getenv('BWCJ_JEDOX_PASSWORD', '')
SECRET = os.getenv('BWCJ_SECRET', '')
LOCAL_DATA = ROOT / 'data' / 'bwcj'
SOURCE = Path(os.getenv('BWCJ_SOURCE', str(ROOT.parents[1] / 'Raw Data_819单从.xlsx')))
PORT = 8018
PG_DSN = os.getenv('BWCJ_PG_DSN', '')
