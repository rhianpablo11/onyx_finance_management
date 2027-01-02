import bcrypt
from datetime import datetime, timedelta
import os
from dotenv import load_dotenv


from pathlib import Path
current_file_path = Path(__file__).resolve()

# 2. Navega até a raiz do projeto. 
# Se este arquivo está em app/main.py, precisa voltar 1 nível (.parent) ou 2 (.parent.parent)
# Ajuste os .parent até chegar na pasta onde o .env está
env_path = current_file_path.parent.parent / '.env'
#(f"Tentando carregar .env de: {env_path}")
load_dotenv(dotenv_path=env_path)


def validate_jwt_secret(secret: str | None) -> str:
    if (
        not secret
        or not secret.strip()
        or secret == 'CHAVE_ALEATORIA'
        or len(secret.encode('utf-8')) < 32
    ):
        raise RuntimeError(
            "secret_key_password must be set with at least 32 bytes and cannot use the default fallback."
        )
    return secret


SECRET_KEY = validate_jwt_secret(os.getenv('secret_key_password'))
SECRET_KEY_JWT = SECRET_KEY
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
ALGORITHM = 'HS256'
DB_URL = os.getenv('DATABASE_URL')
DB_USER = os.getenv('DATABASE_USER')
DB_PASSWORD = os.getenv('DATABASE_PASSWORD')
DB_NAME = os.getenv('DATABASE_NAME')
BIOMETRIC_RP_ID = os.getenv('BIOMETRIC_RP_ID')
BIOMETRIC_RP_NAME = os.getenv('BIOMETRIC_RP_NAME')
BIOMETRIC_ORIGIN = os.getenv('BIOMETRIC_ORIGIN')
PASSWORD_EMAIL = os.getenv('PASSWORD_EMAIL')
API_SELF_URL = os.getenv('API_URL')
ADDRESS_EMAIL = os.getenv('ADDRESS_EMAIL', 'generic@email.com')
ORIGINS_ALLOWED_FOR_API = os.getenv('ORIGINS_ALLOWED', 'http://localhost:5173,http://127.0.0.1:5173')

ORIGINS_ALLOWED_LIST = ORIGINS_ALLOWED_FOR_API.split(',')

def hash_password(password: str):
    password_bytes = password.encode('utf-8')
    password_hash = bcrypt.hashpw(password_bytes, bcrypt.gensalt())
    return password_hash.decode('utf-8')


def compare_password(password_to_compare: str, password_hash: str) -> bool:
    password_bytes = password_to_compare.encode('utf-8')
    password_hash = password_hash.encode('utf-8')

    return bcrypt.checkpw(password_bytes, password_hash)

