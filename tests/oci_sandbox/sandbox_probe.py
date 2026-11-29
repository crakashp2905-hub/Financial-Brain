from pathlib import Path
import time


def inspect_inputs(payload, context):
    selected = Path(context["input_files"][0]).read_text(encoding="utf-8")
    try:
        Path(payload["unmounted_host_path"]).read_text(encoding="utf-8")
    except OSError:
        outside = "DENIED"
    else:
        outside = "READABLE"
    scratch = Path(context["scratch_dir"]) / "result.json"
    scratch.write_text(selected, encoding="utf-8")
    return {"selected": selected, "outside": outside, "scratch_exists": scratch.is_file()}


def sleep_forever(payload, context):
    time.sleep(60)
    return {"unexpected": True}


def fill_scratch(payload, context):
    target = Path(context["scratch_dir"]) / "oversized.bin"
    target.write_bytes(b"x" * payload["bytes"])
    return {"unexpected": "write succeeded"}
