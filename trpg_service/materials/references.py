import re


_URL_PATTERN = re.compile(r"https?://[^\s<>\]）)，。；;\"']+")


def extract_urls(text: str) -> list[str]:
    seen: set[str] = set()
    urls = []
    for url in _URL_PATTERN.findall(text):
        if url in seen:
            continue
        seen.add(url)
        urls.append(url)
    return urls
