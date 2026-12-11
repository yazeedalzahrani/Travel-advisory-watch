import importlib.util, sys, re
spec = importlib.util.spec_from_file_location("u", "scripts/update.py"); u = importlib.util.module_from_spec(spec); spec.loader.exec_module(u)
for url in sys.argv[1:]:
    print("=" * 30, url)
    try:
        raw = u.render(url)
    except Exception as e:
        print("ERR", e); continue
    for m in re.finditer(r'<a [^>]*href="([^"]+)"[^>]*>(.*?)</a>', raw, re.S):
        h, t = m.group(1), re.sub(r"<[^>]+>|\s+", " ", m.group(2)).strip()
        if re.search(r"notice|files|\.pdf|advis|view", h, re.I): print("  A", h[:120], "|", t[:90])
    lines = [re.sub(r"\s+", " ", l).strip() for l in u.clean_text(raw)]
    for l in lines:
        if re.search(r"20(25|26)", l): print("  T", l[:160])
