"""Short annotations for the isolated Studio jobs; never publish raw logs or paths."""
import re
import sys
from pathlib import Path


def summarize(text):
    seen = set()
    for line in text.splitlines():
        # Keep test locations, exception or package names and a short list
        # of known build diagnostics. Do not copy response bodies or values.
        m = re.search(r'File ".*?/(xass-studio|gtk_smoke\.py|xass_studio\.py)", line (\d+)', line)
        j = re.search(r'([A-Za-z0-9_]+\.java):(\d+): (?:error|warning): (.{1,78})',line)
        e = re.match(r'^\s*([A-Za-z0-9_.]+(?:Exception|Error))\b',line)
        hint = None
        if m:
            hint = m[1]+":"+m[2]
        elif j:
            hint = j[1]+":"+j[2]+" "+j[3]
        elif e:
            hint = e[1]
            if re.search(r"GType|type name|GObject|register.*type|could not create",line):
                hint += " GObject type registration"
        elif "android.useAndroidX" in line:
            hint = "AndroidX flag required"
        elif "AssertionError" in line or "AssertionFailedError" in line:
            hint = "Assertion failed"
        elif re.search("No end of stream|could not play generated|cannot open files|GTK initialization failed|unrecognized file format|failed to link|cannot open display",line,re.I):
            hint = re.search("No end of stream|could not play generated|cannot open files|GTK initialization failed|unrecognized file format|failed to link|cannot open display",line,re.I)[0]
        elif re.match(r'^\s*(?:[> ]*(?:Could not (?:find|resolve|determine)|Cannot |Failed to |Execution failed for task|No matching variant|[a-zA-Z]+ version)|[^ ]*NativeSurfaceTest [>].*?FAILED|(?::\S+|A problem occurred) )',line):
            hint = line.strip()[:118]
        if hint:
            label = re.sub(r'[^A-Za-z0-9 .:()_-]', ' ',hint).strip()
            if label and label not in seen:
                seen.add(label)
                yield label


if __name__ == "__main__":
    for message in list(summarize(Path(sys.argv[1]).read_text(errors="replace")))[:14]:
        print("::error::Studio: " + message)
