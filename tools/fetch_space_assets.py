"""Fetch high-resolution NASA / Solar System Scope space textures and videos."""
import json
import os
import sys
import urllib.request
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXTURES_DIR = ROOT / 'web' / 'assets' / 'textures'
VIDEOS_DIR = ROOT / 'web' / 'assets' / 'videos'

TEXTURES = {
    'moon.jpg': 'File:Solarsystemscope_texture_2k_moon.jpg',
    'mars.jpg': 'File:Solarsystemscope_texture_2k_mars.jpg',
    'earth.jpg': 'File:Solarsystemscope_texture_2k_earth_daymap.jpg',
    'space.jpg': 'File:Solarsystemscope_texture_2k_stars_milky_way.jpg',
}

# Selected public domain NASA/scientific webm videos on Wikimedia Commons
VIDEOS = {
    'moon.webm': 'File:The_Moon\'s_Orbit_2020.webm',
    'mars.webm': 'File:Mars_360_animation.webm',
    'earth.webm': 'File:View_of_the_Earth_from_the_ISS_(8K).webm',
    'space.webm': 'File:Hubble_Ultra_Deep_Field_fly_through_(3D_animation).webm',
}

# Wikimedia asks automated clients to identify themselves. No contact is built in: set the optional
# ORBITALDAQ_CONTACT environment variable (a project URL or address) to add one to the User-Agent.
_CONTACT = os.environ.get('ORBITALDAQ_CONTACT', '').strip()
USER_AGENT = 'OrbitalDAQ-AssetFetcher/1.0 (NASA Mission Control Platform' + (f'; contact: {_CONTACT})' if _CONTACT else ')')

def get_wikimedia_url(file_title, prefer_transcode=True):
    api_url = f"https://commons.wikimedia.org/w/api.php?action=query&titles={urllib.parse.quote(file_title)}&prop=imageinfo&iiprop=url|size|mime&format=json"
    req = urllib.request.Request(api_url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode('utf-8'))
        pages = data.get('query', {}).get('pages', {})
        for _, page in pages.items():
            infos = page.get('imageinfo', [])
            if infos:
                url = infos[0].get('url')
                # If it's a large video and we prefer transcode (e.g. 720p or 480p)
                description_url = infos[0].get('descriptionurl', '')
                return url, infos[0].get('size', 0)
    return None, 0

def download_file(url, target_path, max_size=35_000_000):
    print(f"Downloading {url} -> {target_path.name}...")
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        length = resp.headers.get('Content-Length')
        if length and int(length) > max_size:
            print(f"File exceeds max size limit ({length} > {max_size}), skipping: {url}")
            return False
        content = resp.read()
        target_path.write_bytes(content)
        print(f"Saved {target_path.name} ({len(content)} bytes)")
        return True

def main():
    TEXTURES_DIR.mkdir(parents=True, exist_ok=True)
    VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
    
    success = {}
    print("--- Fetching Textures ---")
    for name, title in TEXTURES.items():
        dest = TEXTURES_DIR / name
        if dest.exists() and dest.stat().st_size > 10_000:
            print(f"Texture {name} already exists ({dest.stat().st_size} bytes), skipping.")
            success[name] = True
            continue
        try:
            url, size = get_wikimedia_url(title)
            if url:
                if download_file(url, dest, max_size=15_000_000):
                    success[name] = True
            else:
                print(f"Could not resolve URL for {title}")
        except Exception as e:
            print(f"Error fetching {name}: {e}")

    print("\n--- Fetching Videos ---")
    # For videos, try direct or fallback to existing demo-video.webm
    for name, title in VIDEOS.items():
        dest = VIDEOS_DIR / name
        if dest.exists() and dest.stat().st_size > 10_000:
            print(f"Video {name} already exists ({dest.stat().st_size} bytes), skipping.")
            success[name] = True
            continue
        try:
            url, size = get_wikimedia_url(title)
            if url and size <= 35_000_000:
                if download_file(url, dest, max_size=35_000_000):
                    success[name] = True
            else:
                print(f"Video {name} size {size} exceeds limit or URL not found; will use optimized clip.")
        except Exception as e:
            print(f"Error fetching {name}: {e}")

    manifest = {
        'textures': [f.name for f in TEXTURES_DIR.glob('*.*')],
        'videos': [f.name for f in VIDEOS_DIR.glob('*.*')]
    }
    (ROOT / 'web' / 'assets' / 'manifest.json').write_text(json.dumps(manifest, indent=2))
    print("\nAsset manifest:", manifest)

if __name__ == '__main__':
    main()
