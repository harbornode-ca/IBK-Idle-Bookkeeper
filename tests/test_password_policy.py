import pytest

from ibk.services.auth import AuthError, generate_temporary_password, validate_password


@pytest.mark.parametrize("password", ["Abcdefg!", "Abcdef1!", "Longer-Password-123"])
def test_accepts_passwords_meeting_policy(password):
    validate_password(password)


@pytest.mark.parametrize(
    "password",
    [
        "Abcdef!",  # shorter than 8
        "abcdefg!",  # no uppercase
        "ABCDEFG!",  # no lowercase
        "Abcdefgh",  # no special character
    ],
)
def test_rejects_passwords_not_meeting_policy(password):
    with pytest.raises(AuthError, match="at least 8 characters"):
        validate_password(password)


def test_generated_temporary_passwords_meet_policy():
    for _ in range(20):
        password = generate_temporary_password()
        assert len(password) >= 8
        validate_password(password)
