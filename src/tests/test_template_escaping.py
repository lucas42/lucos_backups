"""Values put into templates are escaped."""
import os
import sys
from unittest.mock import MagicMock, patch


def test_template_values_are_escaped():
    os.environ.setdefault("PORT", "9999")
    stubs = {name: MagicMock() for name in ("utils.tracking", "utils.auth", "utils.config", "schedule_tracker")}
    sys.modules.pop("server", None)
    with patch.dict("sys.modules", stubs):
        import server
    sys.modules.pop("server", None)

    output = server.templateEnv.get_template("403.html.jinja").render(required_scope="<em>x</em>")

    assert "&lt;em&gt;x&lt;/em&gt;" in output
    assert "<em>x</em>" not in output
