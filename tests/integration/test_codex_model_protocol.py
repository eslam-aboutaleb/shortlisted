"""Exercise the real subprocess boundary without spending model tokens."""

import os
import sys

import pytest

from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import LLMMessage, LLMRequest
from app.infrastructure.llm.codex import CodexGateway

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("mode", ["valid", "invalid_schema", "broken_json", "exit", "timeout"])
async def test_model_process_contract_and_cleanup(tmp_path, settings, monkeypatch, mode):
    config = settings.model_copy(deep=True)
    executable = tmp_path / "model-cli"
    pid_file = tmp_path / "pid"
    executable.write_text(
        f"#!{sys.executable}\nimport sys,json,os,time\n"
        f"open({str(pid_file)!r},'w').write(str(os.getpid()))\n"
        "sys.stdin.read()\n"
        f"mode={mode!r}\n"
        "if mode=='timeout':time.sleep(30)\n"
        "if mode=='exit':sys.exit(2)\n"
        "path=sys.argv[sys.argv.index('--output-last-message')+1]\n"
        "value={'ok':'yes'} if mode=='invalid_schema' else {'ok':True}\n"
        "envelope='not json' if mode=='broken_json' else json.dumps({'json':json.dumps(value)})\n"
        "open(path,'w').write(envelope)\n"
        "print(json.dumps({'type':'turn.completed','usage':{'input_tokens':123,'output_tokens':7}}))\n"
    )
    executable.chmod(0o700)
    config.llm.codex_command = str(executable)
    config.llm.request_timeout_seconds = 1 if mode == "timeout" else 5
    gateway = CodexGateway(config)

    async def record(*args, **kwargs):
        pass

    monkeypatch.setattr(gateway, "_record", record)
    request = LLMRequest(
        purpose="classification",
        messages=[LLMMessage(role="user", content="test")],
        prompt_version="test",
    )
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    if mode == "valid":
        response = await gateway.complete_structured(request, schema)
        assert response.parsed == {"ok": True}
        assert response.usage.prompt_tokens == 123 and response.usage.cost_usd is None
    else:
        with pytest.raises((PermanentError, TransientError)):
            await gateway.complete_structured(request, schema)
    if pid_file.exists():
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid_file.read_text()), 0)
