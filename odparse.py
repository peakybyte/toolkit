import re

def current_value(text, section):
    lines = text.splitlines()
    start = next((i for i,line in enumerate(lines) if line.strip() == section+":"), None)
    if start is None: raise ValueError("Missing "+section)
    pattern = r"\s*1:\s*(\d+)\s*MHz\s*" if section in ("OD_SCLK", "OD_MCLK") else r"\s*(-?\d+)\s*mV\s*"
    for line in lines[start+1:]:
        if re.match(r"\s*[A-Za-z_]", line): break
        m = re.fullmatch(pattern,line,re.I)
        if m: return int(m[1])
    raise ValueError("Missing current maximum/offset: "+section)
