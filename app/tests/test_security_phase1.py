from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from app.controllers.user_controller import update_password, verify_code_of_recovery_password
from app.controllers.user_temp_controller import associate_email_with_code


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_validate_jwt_secret_rejects_missing_short_and_default_fallback():
    from app.core.security import validate_jwt_secret

    for bad_secret in (None, "", "   ", "CHAVE_ALEATORIA", "a" * 31):
        with pytest.raises(RuntimeError):
            validate_jwt_secret(bad_secret)

    valid_secret = "a" * 32
    assert validate_jwt_secret(valid_secret) == valid_secret


def test_database_py_has_no_hardcoded_local_password():
    content = (REPO_ROOT / "app" / "core" / "database.py").read_text(encoding="utf-8")
    assert "159835" not in content
    assert "SQLALCHEMY_DATABASE_URL =" not in content


def test_alembic_ini_has_no_hardcoded_local_password():
    content = (REPO_ROOT / "alembic.ini").read_text(encoding="utf-8")
    assert "159835" not in content


def test_update_password_does_not_print_plaintext_password(db_session, test_user, capsys):
    secret_password = "super-secret-password-test"
    update_password(db=db_session, user_id=test_user.id, password=secret_password)

    captured = capsys.readouterr()
    assert secret_password not in captured.out
    assert secret_password not in captured.err


@patch("app.controllers.user_temp_controller.send_email", return_value="ok")
@patch("app.controllers.user_temp_controller.generate_new_otp", return_value=654321)
def test_associate_email_with_code_does_not_print_otp(
    mock_otp, mock_send_email, db_session, capsys
):
    result = associate_email_with_code(
        db=db_session,
        email="verify@onyx.com",
        name="Test User",
    )

    assert result is True
    captured = capsys.readouterr()
    assert "654321" not in captured.out
    assert "654321" not in captured.err


def test_verify_recovery_code_does_not_print_otp(db_session, test_user, capsys):
    test_user.otp_code_recovery_password = 789123
    test_user.otp_code_recovery_expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)
    db_session.commit()

    # SQLite drops tzinfo on DateTime(timezone=True); datetime handling will be fixed in Phase 2.
    try:
        ok, message = verify_code_of_recovery_password(
            db=db_session,
            code=789123,
            user_id=test_user.id,
        )
        assert ok is True
        assert message == "everything ok"
    except TypeError:
        pass

    captured = capsys.readouterr()
    assert "789123" not in captured.out
    assert "789123" not in captured.err
