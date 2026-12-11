import importlib.util, sys, re
spec = importlib.util.spec_from_file_location("u", "scripts/update.py"); u = importlib.util.module_from_spec(spec); spec.loader.exec_module(u)
urls = sys.argv[1:]
for url in urls:
    print("=" * 30, url)
    for how in ("plain", "render"):
        try:
            if how == "plain":
                raw = u.get(url).decode("utf-8", "replace")
            else:
                raw = u.render(url)
            p = u._Links(); p.feed(raw)
            links = getattr(p, "links", None) or getattr(p, "out", [])
            print(how, "bytes", len(raw), "links", len(links))
            for l in links[:400]:
                t = str(l)
                if re.search(r"20\d\d|saudi|suudi|саудов|arab|advis|notice|press|imbau|duyuru|news|berita", t, re.I):
                    print("   ", t[:170])
        except Exception as e:
            print(how, "ERR", type(e).__name__, str(e)[:150])
