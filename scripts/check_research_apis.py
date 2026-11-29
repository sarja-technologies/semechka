"""One request each to the real arXiv, Crossref and OpenAlex APIs, parsed with the research tools' own normalisers.

Run from a host with internet (Aurora), NOT through the workhost: it confirms that today's real response shapes still parse.
Three requests in total, a generic user agent, no contact details, nothing stored. Usage:
    PYTHONPATH=backend python scripts/check_research_apis.py
"""
from __future__ import annotations

import sys
import time

import httpx

from semechka.work.tools import research as R
from semechka.work.websafety import USER_AGENT

Q = "graph neural networks"


def main() -> int:
    bad = 0
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True) as c:
        for provider in ("arxiv", "crossref", "openalex"):
            url = R._academic_url(provider, Q, 3, None)
            t = time.monotonic()
            try:
                r = c.get(url)
                recs = R._PARSERS[provider](r.text) if r.status_code == 200 else []
                ok = r.status_code == 200 and len(recs) >= 1 and all(x["title"] and x["url"] for x in recs)
                print(f"{provider}: HTTP {r.status_code} in {time.monotonic() - t:.1f}s, {len(recs)} records, ok={ok}")
                for x in recs[:2]:
                    print(f"   - {x['title'][:70]} | {', '.join(x['authors'][:2])} | {x['year']} | {x['venue'][:40]} | doi={x['doi'] or '-'}"
                          f" | abstract={len(x['abstract'])} chars | pdf={'yes' if x['pdf_url'] else 'no'}")
                bad += 0 if ok else 1
            except Exception as e:  # noqa: BLE001
                print(f"{provider}: FAILED {type(e).__name__}: {str(e)[:120]}")
                bad += 1
            if provider == "arxiv":
                time.sleep(3)           # arXiv asks for one request every three seconds
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
