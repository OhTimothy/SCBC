import os
import json
import re
import time
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup
from google import genai
from google.genai import types

LIST_URL = "https://central.or.kr/sharing/weekly/"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

def get_latest_bulletin_files():
    """주보 게시판(KBoard)에서 가장 최신 글의 이미지/PDF URL 목록을 가져옵니다."""
    res = requests.get(LIST_URL, headers=HEADERS, timeout=20)
    res.raise_for_status()
    soup = BeautifulSoup(res.text, "html.parser")

    # 게시판 첫 번째(최신) 글 링크 찾기
    post_link = None
    for a in soup.select("a[href]"):
        href = a["href"]
        text = a.get_text(strip=True)
        if "mod=document" in href and re.search(r"202\d년\s*\d+월\s*\d+일", text):
            post_link = urljoin(LIST_URL, href)
            break

    if not post_link:
        for a in soup.select("a[href]"):
            text = a.get_text(strip=True)
            if re.search(r"202\d년\s*\d+월\s*\d+일", text):
                post_link = urljoin(LIST_URL, a["href"])
                break

    if not post_link:
        raise ValueError("최신 주보 게시물 링크를 찾지 못했습니다.")

    post_res = requests.get(post_link, headers=HEADERS, timeout=20)
    post_res.raise_for_status()
    post_soup = BeautifulSoup(post_res.text, "html.parser")

    files = []

    # 1) KBoard 첨부파일 다운로드 링크 / PDF 링크 우선 탐색
    for a in post_soup.select(
        ".kboard-attach a[href], a[href*='action=kboard_file_download'], a[href$='.pdf'], a[href*='.pdf?']"
    ):
        href = a.get("href", "")
        if href and href not in files:
            files.append(urljoin(post_link, href))

    # 2) 본문 내 주보 이미지 탐색 (KBoard / 워드프레스 공통)
    if not files:
        selectors = [
            ".kboard-content img",
            ".kboard-document-wrap img",
            ".entry-content img",
            "article img",
            "img[src*='wp-content/uploads']",
            "img[src*='kboard_attached']",
        ]
        for sel in selectors:
            for img in post_soup.select(sel):
                src = img.get("src") or img.get("data-src") or ""
                if not src or src.startswith("data:"):
                    continue
                # 아이콘/로고/이모지 제외
                if any(skip in src.lower() for skip in ["logo", "icon", "emoji", "avatar", "button"]):
                    continue
                full_url = urljoin(post_link, src)
                if full_url not in files:
                    files.append(full_url)

    # 3) 여전히 못 찾았을 때 디버깅용 출력
    if not files:
        all_imgs = [img.get("src") for img in post_soup.select("img") if img.get("src")]
        print("게시물 내 발견된 전체 img 태그 수:", len(all_imgs))
        for u in all_imgs[:10]:
            print(" -", u)

    return post_link, files

def download_file(url, idx):
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    ctype = r.headers.get("Content-Type", "").lower()
    if "pdf" in ctype or ".pdf" in url.lower():
        ext, mime = ".pdf", "application/pdf"
    elif "png" in ctype or ".png" in url.lower():
        ext, mime = ".png", "image/png"
    else:
        ext, mime = ".jpg", "image/jpeg"

    path = f"/tmp/bulletin_{idx}{ext}"
    with open(path, "wb") as f:
        f.write(r.content)
    return path, mime

def fetch_hymn_lyrics(hymn_number):
    """한국찬송가공회(hymnkorea.org/48)에서 찬송가 장수로 검색해 실제 가사를 가져옵니다."""
    digits = re.sub(r"\D", "", str(hymn_number or ""))
    if not digits:
        return []

    num3 = digits.zfill(3)
    search_url = f"https://hymnkorea.org/48?keyword_type=all&keyword={num3}%EC%9E%A5"
    print("찬송가 검색:", search_url)

    try:
        res = requests.get(search_url, headers=HEADERS, timeout=15)
        res.raise_for_status()
        soup = BeautifulSoup(res.text, "html.parser")

        # 검색 결과 목록에서 해당 장수(예: 008장 또는 8장) 게시글 링크 찾기
        post_url = None
        for a in soup.select("a[href]"):
            text = a.get_text(strip=True)
            if f"{num3}장" in text or f"{int(digits)}장" in text:
                href = a["href"]
                if "bmode=view" in href or "idx=" in href or "/48/" in href:
                    post_url = urljoin(search_url, href)
                    break

        if not post_url:
            print("찬송가 게시글 링크를 찾지 못했습니다.")
            return []

        post_res = requests.get(post_url, headers=HEADERS, timeout=15)
        post_res.raise_for_status()
        post_soup = BeautifulSoup(post_res.text, "html.parser")

        # 본문 영역 텍스트 추출 (아임웹/일반 게시판 구조 대응)
        content_el = (
            post_soup.select_one(".board_txt_area")
            or post_soup.select_one(".fr-view")
            or post_soup.select_one("article")
            or post_soup.select_one(".view_content")
        )
        if not content_el:
            print("찬송가 본문 영역을 찾지 못했습니다.")
            return []

        raw_text = content_el.get_text("\n", strip=True)
        # "1.", "2.", "1절", "2절" 패턴으로 절 나누기
        parts = re.split(r"\n(?=\d+[\.\)]\s*|\d+절)", raw_text)
        verses = [p.strip() for p in parts if len(p.strip()) > 10]
        return verses

    except Exception as e:
        print(f"찬송가 크롤링 중 오류: {e}")
        return []

def main():
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    post_link, file_urls = get_latest_bulletin_files()
    print("대상 게시물:", post_link)
    print("수집된 파일:", file_urls)

    if not file_urls:
        raise ValueError(f"주보 파일(이미지/PDF)이 없습니다: {post_link}")

    contents = []
    for idx, url in enumerate(file_urls[:6]):
        path, mime = download_file(url, idx)
        with open(path, "rb") as f:
            contents.append(types.Part.from_bytes(data=f.read(), mime_type=mime))

    prompt = """
첨부한 수원중앙침례교회 주보를 읽고 아래 JSON 형식으로만 정확히 추출하세요.
주의:
- 주보에 없는 담당자/광고 내용은 임의로 지어내지 말고 빈 문자열("")이나 빈 배열([])로 두세요.
- 2페이지 찬송(hymn)은 주보에 장수와 제목만 있더라도, 해당 새찬송가의 1절부터 마지막 절(보통 3~4절)까지 전체 가사를 채워 verses 배열로 넣으세요.
- 4페이지 성경 본문(bibleVerses)도 주보에 장절(bibleRef)만 적혀 있다면, 개역개정 본문으로 해당 절을 모두 채워 넣으세요.
- 1부, 2부, 3부 표의 열(세로 칸) 위치를 정확히 구분해서 읽으세요.
- 봉헌특송, 찬양대 등 어떤 항목이 2개 열만 병합되어 있다면(예: 1부는 별도 칸이고 2·3부만 병합), 병합된 칸의 내용을 해당 열(2부와 3부)에만 넣고 병합되지 않은 열(1부)에는 1부 칸의 내용을 그대로 넣으세요.
- 3개 열이 모두 병합된 항목만 1·2·3부 모두에 동일하게 넣으세요.
- preacher에는 주보 '말씀' 칸에 적힌 설교자의 이름과 직분(호칭)을 그대로 넣으세요 (예: 고명진 담임목사).

{
  "date": "2026년 12월 27일",
  "motto": "표어",
  "mottoVerse": "성경구절",
  "sermonTitle": "설교 제목",
  "preacher": "설교자 이름 및 호칭",
  "bibleRef": "로마서 6:20-23",
  "bibleVerses": [
    {"verse": 20, "text": "개역개정 본문"}
  ],
  "hymn": {
    "number": "8",
    "title": "거룩 거룩 거룩 전능하신 주님",
    "verses": ["1절 전체 가사", "2절 전체 가사"]
  },
  "services": {
    "1": {
      "prayer": "목회기도 담당자",
      "offeringPrayer": "봉헌기도 담당자",
      "offeringSong": "봉헌송 담당자/곡명",
      "scriptureReader": "성경봉독 담당자",
      "choir": "찬양대 이름",
      "choirSong": "찬양대 곡명"
    },
    "2": { "prayer": "", "offeringPrayer": "", "offeringSong": "", "scriptureReader": "", "choir": "", "choirSong": "" },
    "3": { "prayer": "", "offeringPrayer": "", "offeringSong": "", "scriptureReader": "", "choir": "", "choirSong": "" }
  },
  "announcements": [
    {"tag": "예배", "title": "광고 제목", "body": "광고 상세 내용"}
  ]
}
"""
    contents.append(prompt)

    response = None
    max_attempts = 5
    for attempt in range(max_attempts):
        try:
            response = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=contents,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json"
                ),
            )
            break
        except Exception as e:
            if "503" in str(e) or "UNAVAILABLE" in str(e):
                wait_sec = 15 * (attempt + 1)
                print(f"서버 일시 과부하(503). {wait_sec}초 후 재시도합니다... ({attempt + 1}/{max_attempts})")
                time.sleep(wait_sec)
            else:
                raise

    if response is None:
        raise RuntimeError(f"{max_attempts}회 재시도에도 Gemini 서버 응답이 없습니다.")

    data = json.loads(response.text)

    if not data.get("sermonTitle") or not data.get("bibleRef"):
        raise ValueError("추출된 데이터에 필수 항목(설교 제목/본문)이 비어 있습니다.")

    # 한국찬송가공회에서 실제 가사 가져와 덮어쓰기
    if data.get("hymn", {}).get("number"):
        official_verses = fetch_hymn_lyrics(data["hymn"]["number"])
        if official_verses:
            data["hymn"]["verses"] = official_verses
            print(f"찬송가 {data['hymn']['number']}장 공식 가사 {len(official_verses)}절 반영 완료")

    data["sourceUrl"] = post_link
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    print("data.json 업데이트 완료:", data["date"])

if __name__ == "__main__":
    main()
