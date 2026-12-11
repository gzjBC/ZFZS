"""账号与会话：API-01 / 02 / 03 / 05 / 06 的业务规则。"""

from __future__ import annotations

import pytest

from app.core.errors import AppError
from app.repositories import settings as settings_repo
from app.schemas.requests import ChangeEmailIn, ChangePasswordIn, LoginIn, RegisterIn
from app.services import auth


def expect_code(code: int, fn):
    with pytest.raises(AppError) as info:
        fn()
    assert info.value.code == code
    return info.value


def test_register_success_creates_default_settings(db):
    data = auth.register(
        db,
        RegisterIn(
            username="NewUser_1",
            email="new@example.com",
            password="abc123",
            password_confirm="abc123",
        ),
    )
    assert data["user_id"] > 0
    assert data["username"] == "NewUser_1"
    assert settings_repo.is_notify_enabled(db, data["user_id"]) is True


def test_register_trims_whitespace(db):
    data = auth.register(
        db,
        RegisterIn(
            username="  spaced  ",
            email="  spaced@example.com  ",
            password="abc123",
            password_confirm="abc123",
        ),
    )
    assert data["username"] == "spaced"


def test_register_username_case_insensitive_unique(db):
    auth.register(
        db,
        RegisterIn(username="Sakura", email="a@example.com", password="abc123", password_confirm="abc123"),
    )
    expect_code(
        1102,
        lambda: auth.register(
            db,
            RegisterIn(
                username="sakura", email="b@example.com", password="abc123", password_confirm="abc123"
            ),
        ),
    )


def test_register_email_unique(db):
    auth.register(
        db,
        RegisterIn(username="first", email="dup@example.com", password="abc123", password_confirm="abc123"),
    )
    expect_code(
        1103,
        lambda: auth.register(
            db,
            RegisterIn(
                username="second",
                email="DUP@example.com",
                password="abc123",
                password_confirm="abc123",
            ),
        ),
    )


@pytest.mark.parametrize(
    "payload",
    [
        RegisterIn(username="ab", email="a@example.com", password="abc123", password_confirm="abc123"),
        RegisterIn(username="ok_name", email="bad-email", password="abc123", password_confirm="abc123"),
        RegisterIn(username="ok_name", email="a@example.com", password="123", password_confirm="123"),
        RegisterIn(username="ok_name", email="a@example.com", password="      ", password_confirm="      "),
        RegisterIn(username="ok_name", email="a@example.com", password="abc123", password_confirm="abc124"),
        RegisterIn(username="", email="a@example.com", password="abc123", password_confirm="abc123"),
    ],
)
def test_register_invalid_inputs(db, payload):
    expect_code(1001, lambda: auth.register(db, payload))


def test_login_ok_and_failures(db, user_a):
    user = auth.login(db, LoginIn(username="SAKURA", password="123456"))
    assert user.id == user_a.id

    expect_code(1101, lambda: auth.login(db, LoginIn(username="sakura", password="wrong")))
    expect_code(1101, lambda: auth.login(db, LoginIn(username="nobody", password="123456")))
    expect_code(1001, lambda: auth.login(db, LoginIn(username="", password="123456")))


def test_change_password_bumps_credential_version(db, user_a):
    before = user_a.credential_version
    auth.change_password(
        db,
        user_a,
        ChangePasswordIn(
            current_password="123456",
            new_password="newpass1",
            new_password_confirm="newpass1",
        ),
    )
    assert user_a.credential_version == before + 1
    expect_code(1101, lambda: auth.login(db, LoginIn(username="sakura", password="123456")))
    assert auth.login(db, LoginIn(username="sakura", password="newpass1")).id == user_a.id


def test_change_password_errors(db, user_a):
    expect_code(
        1106,
        lambda: auth.change_password(
            db,
            user_a,
            ChangePasswordIn(
                current_password="bad", new_password="newpass1", new_password_confirm="newpass1"
            ),
        ),
    )
    expect_code(
        1107,
        lambda: auth.change_password(
            db,
            user_a,
            ChangePasswordIn(
                current_password="123456", new_password="123456", new_password_confirm="123456"
            ),
        ),
    )
    expect_code(
        1001,
        lambda: auth.change_password(
            db,
            user_a,
            ChangePasswordIn(
                current_password="123456", new_password="newpass1", new_password_confirm="newpass2"
            ),
        ),
    )


def test_change_email(db, user_a, user_b):
    expect_code(
        1103,
        lambda: auth.change_email(
            db, user_a, ChangeEmailIn(current_password="123456", email="kagura@example.com")
        ),
    )
    assert auth.change_email(
        db, user_a, ChangeEmailIn(current_password="123456", email="sakura@example.com")
    ) == {"email": "sakura@example.com"}  # 同邮箱视为成功

    result = auth.change_email(
        db, user_a, ChangeEmailIn(current_password="123456", email="brand-new@example.com")
    )
    assert result["email"] == "brand-new@example.com"
    expect_code(
        1106,
        lambda: auth.change_email(
            db, user_a, ChangeEmailIn(current_password="wrong", email="x@example.com")
        ),
    )