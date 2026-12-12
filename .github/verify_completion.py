"""Drive the installed `llm` executable and Click-generated completion scripts."""
from importlib.metadata import version
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


mode = sys.argv[1]
assert mode in ("baseline", "fixed")
scratch = Path(tempfile.mkdtemp(prefix="llm-completion-", dir=os.environ["RUNNER_TEMP"]))
env = {
    "HOME": str(scratch),
    "LLM_USER_PATH": str(scratch / "llm-home"),
    "LLM_LOAD_PLUGINS": "",
    "PATH": os.environ["PATH"],
    "PYTHONUTF8": "1",
    "TERM": "xterm",
}
prefix = "fixtures/inv"
target = "fixtures/invoice scan.png"
(scratch / "fixtures").mkdir()
(scratch / target).write_bytes(b"completion only")
(scratch / "fixtures" / "elsewhere.png").write_bytes(b"unrelated")


def execute(*command, **variables):
    result = subprocess.run(
        command, cwd=scratch, env={**env, **variables}, stdin=subprocess.DEVNULL,
        text=True, capture_output=True, timeout=40,
    )
    assert result.returncode == 0, (command, result.returncode, result.stderr[-1000:])
    return result.stdout.rstrip("\n")


print(json.dumps({
    "mode": mode, "platform": sys.platform, "llm": execute("llm", "--version"),
    "click": version("click"), "click-default-group": version("click-default-group"),
}), flush=True)
failures = []
for shell in ("zsh", "fish"):
    for route in ("llm", "llm prompt"):
        def complete(option):
            words = f"{route} {option} {prefix}"
            cword = prefix if shell == "fish" else str(len(words.split()) - 1)
            return execute(
                "llm", _LLM_COMPLETE=shell + "_complete", COMP_WORDS=words,
                COMP_CWORD=cword,
            )

        control = complete("-d")
        expected = f"file,{prefix}" if shell == "fish" else f"file\n{prefix}\n_"
        assert control == expected, (shell, route, "database control", control, expected)
        for option in ("-a", "--attachment"):
            result = complete(option)
            print(json.dumps({
                "protocol": shell, "route": route, "option": option,
                "control": control, "actual": result,
            }), flush=True)
            if result != control:
                failures.append([shell, route, option])


def generated(shell):
    source = execute("llm", _LLM_COMPLETE=shell + "_source")
    assert "_llm_completion" in source, source[:120]
    path = scratch / ("init." + shell)
    path.write_text(source + "\n")
    return str(path)


if shutil.which("fish"):
    source = generated("fish")
    for option in ("-d", "-a"):
        script = f"source '{source}'; complete -C 'llm {option} {prefix}'; true"
        candidates = execute("fish", "--no-config", "-c", script)
        print(json.dumps({"fish_files": candidates, "option": option}), flush=True)
        files = [line.split("\t")[0].replace("\\ ", " ") for line in candidates.splitlines()]
        if option == "-d":
            assert target in files, ("fish database file control", files)
        elif target not in files:
            failures.append(["fish", "real file candidates", option])
else:
    print("Native fish unavailable. Only the fish protocol ran.", flush=True)

if shutil.which("zsh"):
    source = generated("zsh")
    # Check that Click's generated binding really delegates to zsh's pathname
    # helper. Its invocation is captured outside the interactive line editor.
    script = """
        compdef() { :; }
        _path_files() { print -r -- "delegated:$*"; }
        source "$SCRIPT"
        words=(llm "$OPTION" "$PREFIX")
        CURRENT=3
        _llm_completion
        true
    """
    for option in ("-d", "-a"):
        output = execute("zsh", "-f", "-c", script, SCRIPT=source, OPTION=option, PREFIX=prefix)
        print(json.dumps({"zsh_binding": output, "option": option}), flush=True)
        if option == "-d":
            assert output == "delegated:-f", ("zsh database control", output)
        elif output != "delegated:-f":
            failures.append(["zsh", "generated binding", option])
else:
    print("Native zsh unavailable. Only the zsh protocol ran.", flush=True)

print(json.dumps({"mode": mode, "missing_attachment_completions": failures}), flush=True)
assert not failures, "Attachments must supply file completion just like -d"
