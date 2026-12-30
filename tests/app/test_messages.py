from flower.app.messages import rule_message
from flower.engine.errors import NestedRemoteError


def test_nested_remote_error_has_a_user_message():
    assert rule_message(NestedRemoteError("x")) == \
        "Un sous-arbre distant ne peut pas être imbriqué dans un autre."
