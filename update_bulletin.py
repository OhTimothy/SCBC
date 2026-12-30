import os
import json
import re
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup
from google import genai
from google.genai import types

LIST_URL = "https://central.or.kr/sharing/weekly/"
HEADERS = {"User-Agent": "Mozilla/5.0"}

def get_latest_bulletin_files():
    """주보 게시판에서 가장 최신 글의 이미지/PDF URL 목록을 가져옵니다."""
    res = requests.get(LIST_URL, headers=HEADERS, timeout=20)
    res.raise_for_status()
    soup = BeautifulSoup(res.text, "html.parser")

    # 게시판 첫 번째(최신) 글 링크 찾기
    post_link = None
    for a in soup.select("a[href]"):
        href = a["href"]
        text = a.get_text(strip=True)
        if re.search(r"202\d년\s*\d+월\s*\d+일", text):
            post_link = urljoin(LIST_URL, href)
            break

    if not post_link:
        raise ValueError("최신 주보 게시물 링크를 찾지 못했습니다.")

    post_res = requests.get(post_link, headers=HEADERS, timeout=20)
    post_res.raise_for_status()
    post_soup = BeautifulSoup(post_res.text, "html.parser")

    # 본문 내 PDF 또는 주보 이미지 수집
    files = []
    for a in post_soup.select("a[href$='.pdf'], a[href*='download']"):
        files.append(urljoin(post_link, a["href"]))
    if not files:
        for img in post_soup.select("article img, .board_view img, .entry-content img"):
            src = img.get("src")
            if src:
                files.append(urljoin(post_link, src))

    return post_link, files

def download_file(url, idx):
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    ctype = r.headers.get("Content-Type", "")
    ext = ".pdf" if "pdf" in ctype or url.lower().endswith(".pdf") else ".jpg"
    path = f"/tmp/bulletin_{idx}{ext}"
    with open(path, "wb") as f:
        f.write(r.content)
    return path, "application/pdf" if ext == ".pdf" else "image/jpeg"

def main():
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    post_link, file_urls = get_latest_bulletin_files()

    if not file_urls:
        raise ValueError(f"주보 파일(이미지/PDF)이 없습니다: {post_link}")

    contents = []
    for idx, url in enumerate(file_urls[:6]):  # 최대 6개 파일(PDF 또는 이미지)
        path, mime = download_file(url, idx)
        with open(path, "rb") as f:
            contents.append(types.Part.from_bytes(data=f.read(), mime_type=mime))

    prompt = """
첨부한 수원중앙침례교회 주보를 읽고 아래 JSON 형식으로만 정확히 추출하세요.
주의:
- 주보에 없는 내용은 임의로 지어내지 말고 빈 문자열("")이나 빈 배열([])로 두세요.
- 2페이지 찬송(hymn)은 새찬송가 장수, 제목, 그리고 1절부터 마지막 절까지 전체 가사를 배열로 넣으세요.
- 광고(announcements)는 주보에 실린 실제 광고를 하나씩 개별 객체로 모두 추출하세요.
- 1부, 2부, 3부의 담당자(목회기도, 봉헌기도, 봉헌송, 성경봉독, 찬양대)가 다르면 각각 정확히 채우세요.

{
  "date": "2026년 12월 27일",
  "motto": "표어",
  "mottoVerse": "성경구절",
  "sermonTitle": "설교 제목",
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

    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=contents,
        config=types.GenerateContentConfig(
            response_mime_type="application/json"
        ),
    )

    data = json.loads(response.text)

    # 안전장치: 필수 항목이 비어 있으면 기존 data.json을 덮어쓰지 않음
    if not data.get("sermonTitle") or not data.get("bibleRef"):
        raise ValueError("추출된 데이터에 필수 항목(설교 제목/본문)이 비어 있습니다.")

    data["sourceUrl"] = post_link
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    print("data.json 업데이트 완료:", data["date"])

if __name__ == "__main__":
    main()
