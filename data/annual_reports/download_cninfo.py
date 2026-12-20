"""从巨潮资讯网下载年报/公告 PDF（教学项目语料准备用）。

用法：python data/annual_reports/download_cninfo.py
输出：data/annual_reports/raw/ 下的 PDF + manifest.json
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent / "raw"
BASE.mkdir(parents=True, exist_ok=True)

TOPSEARCH = "http://www.cninfo.com.cn/new/information/topSearch/query"
QUERY = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
STATIC = "https://static.cninfo.com.cn/"
HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://www.cninfo.com.cn/",
    "X-Requested-With": "XMLHttpRequest",
}

COMPANIES = [
    ("300750", "宁德时代", "szse"),
    ("002594", "比亚迪", "szse"),
]
ANNUAL_YEARS = {2023, 2024, 2025}
KEYWORDS = [
    "产销快报", "业绩预告", "业绩快报", "回购", "对外投资", "投资",
    "问询函", "关注函", "计提", "员工持股", "股东会决议", "董事会",
]
EXCLUDE_TITLE = re.compile(r"H股|翌日披露报表|英文|摘要|更正|取消|撤回")
MAX_ANNOUNCEMENTS = 8
MAX_PER_KEYWORD = 2


def post(url: str, data: dict) -> dict:
    req = urllib.request.Request(
        url,
        data=urllib.parse.urlencode(data).encode("utf-8"),
        headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def resolve_org_id(code: str) -> str:
    data = post(TOPSEARCH, {"keyWord": code, "maxNum": 10})
    for item in data:
        if item.get("code") == code:
            return item["orgId"]
    raise RuntimeError(f"未找到 {code} 的 orgId: {data}")


def query_all(code: str, org_id: str, column: str, *, category: str = "",
              se_date: str = "") -> list[dict]:
    out: list[dict] = []
    for page in range(1, 11):
        data = post(QUERY, {
            "pageNum": page, "pageSize": 100, "column": column,
            "tabName": "fulltext", "plate": "",
            "stock": f"{code},{org_id}", "searchkey": "", "secid": "",
            "category": category, "trade": "", "seDate": se_date,
            "sortName": "", "sortType": "", "isHLtitle": "false",
        })
        items = data.get("announcements") or []
        out.extend(items)
        if len(items) < 100:
            break
        time.sleep(0.2)
    return out


def pick_annuals(items: list[dict]) -> list[dict]:
    picked: dict[int, dict] = {}
    for item in items:
        title = item.get("announcementTitle", "")
        m = re.fullmatch(r"(20\d{2})年年度报告", title)
        if m and int(m.group(1)) in ANNUAL_YEARS:
            picked.setdefault(int(m.group(1)), item)
    return [picked[y] for y in sorted(picked)]


def pick_announcements(items: list[dict]) -> list[dict]:
    candidates = [a for a in items if not EXCLUDE_TITLE.search(a.get("announcementTitle", ""))]
    per_kw: dict[str, int] = {}
    picked: list[dict] = []
    for item in sorted(candidates, key=lambda a: a.get("announcementTime", 0), reverse=True):
        title = item.get("announcementTitle", "")
        kw = next((k for k in KEYWORDS if k in title), None)
        if kw is None or per_kw.get(kw, 0) >= MAX_PER_KEYWORD:
            continue
        per_kw[kw] = per_kw.get(kw, 0) + 1
        picked.append(item)
        if len(picked) >= MAX_ANNOUNCEMENTS:
            break
    return picked


def safe_stem(text: str, limit: int = 24) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "_", text).strip("_")
    return s[:limit]


def download_pdf(url: str, dest: Path) -> bool:
    if dest.exists() and dest.stat().st_size > 1024:
        return False
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=90) as resp, dest.open("wb") as f:
        head = resp.read(4)
        if head != b"%PDF":
            raise RuntimeError(f"非 PDF 内容: {url}")
        f.write(head)
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            f.write(chunk)
    return True


def main() -> None:
    manifest: list[dict] = []
    for code, name, column in COMPANIES:
        org_id = resolve_org_id(code)
        print(f"[{name}] orgId={org_id}")

        annual_items = query_all(code, org_id, column, category="category_ndbg_szsh",
                                 se_date="2023-01-01~2026-12-31")
        annuals = pick_annuals(annual_items)
        print(f"[{name}] 年报 {len(annuals)} 份: {[a['announcementTitle'] for a in annuals]}")

        notice_items = query_all(code, org_id, column, se_date="2026-01-01~2026-11-30")
        notices = pick_announcements(notice_items)
        print(f"[{name}] 公告 {len(notices)} 份: {[a['announcementTitle'] for a in notices]}")

        for item, kind in [(a, "年报") for a in annuals] + [(a, "公告") for a in notices]:
            title = item["announcementTitle"]
            date = time.strftime("%Y-%m-%d", time.localtime(item["announcementTime"] / 1000))
            if kind == "年报":
                year = re.search(r"(20\d{2})年", title).group(1)
                fname = f"{name}_{year}_年报.pdf"
            else:
                fname = f"{name}_{date}_公告_{safe_stem(title)}_{item['announcementId']}.pdf"
            dest = BASE / fname
            url = STATIC + item["adjunctUrl"]
            try:
                changed = download_pdf(url, dest)
            except Exception as exc:  # 单个失败不中断整批
                print(f"  ! 失败 {title}: {exc}")
                continue
            print(f"  {'下载' if changed else '跳过'} {dest.name} ({dest.stat().st_size // 1024} KB)")
            manifest.append({
                "company": name, "code": code, "kind": kind, "title": title,
                "date": date, "file": dest.name, "url": url,
                "announcement_id": item["announcementId"],
            })
        time.sleep(0.3)

    (BASE / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"完成：{len(manifest)} 份 PDF，manifest 在 {BASE / 'manifest.json'}")


if __name__ == "__main__":
    main()
