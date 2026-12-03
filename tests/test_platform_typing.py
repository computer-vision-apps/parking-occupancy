"""Type checks must pass for every platform the project runs on, not only the developer's."""

import pytest
from mypy import api

ROOT_TARGETS = ["backend", "tools"]


@pytest.mark.parametrize("platform", ["linux", "win32", "darwin"])
def test_tools_typecheck_on_each_platform(platform: str):
    stdout, stderr, status = api.run(["--platform", platform, "--no-incremental", *ROOT_TARGETS])
    assert status == 0, stdout + stderr
