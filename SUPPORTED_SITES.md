# Supported Sites & Links

GalleryGrabber uses **`gallery-dl`** under the hood, supporting hundreds of image, manga, and gallery websites. Below are the sites with dedicated built-in integration and common examples.

## Sites with Built-in Enhancements

| Site | Example URL | Notes |
| --- | --- | --- |
| **X / Twitter** | `https://x.com/<username>` | Supports `/media`, `/posts`, `/reposts`, `/likes`, and automatic category folders. Browser cookies recommended. |
| **Pixiv** | `https://www.pixiv.net/en/users/<id>` | Built-in OAuth PKCE login in *Settings → Authentication*. Imports original tags automatically. |
| **Danbooru / Boorus** | `https://danbooru.donmai.us/posts?tags=character_(series)` | Supports tag URLs with parentheses, automatic tag import, and optional account cookies (Gelbooru, Rule34, Safebooru, etc.). |
| **Manga / Chapters** | `https://mangadex.org/title/<id>` | Automatically organizes chapters into `Vol. / Cap.` subfolders (works with MangaDex, Webtoon, and chapter-based extractors). |

## Other Popular Supported Sites
GalleryGrabber also supports browser cookie extraction and Netscape `cookies.txt` import for sites that require login:
- **Instagram** (`https://www.instagram.com/<username>/`)
- **Reddit** (`https://www.reddit.com/r/<subreddit>/` or `https://www.reddit.com/user/<name>/`)
- **DeviantArt** (`https://www.deviantart.com/<artist>`)
- **FurAffinity** (`https://www.furaffinity.net/user/<name>/`)
- **Newgrounds** (`https://www.newgrounds.com/` / artist pages)
- **Tumblr** (`https://<blog>.tumblr.com/`)
- **ArtStation** (`https://www.artstation.com/<artist>`)
- **ExHentai / E-Hentai** (`https://e-hentai.org/g/...`)
- **Patreon / SubscribeStar / Kemono / Coomer**

## Full List
For the complete list of supported domains and URL patterns, see the official `gallery-dl` documentation:
- https://github.com/mikf/gallery-dl/blob/master/docs/supportedsites.md
