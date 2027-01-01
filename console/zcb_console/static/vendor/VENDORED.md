# Vendored files

Four files, each copied unchanged out of an npm package's published tarball (fetched from the npm registry on
2026-11-27). How: each tarball was checked against the registry's integrity value, unpacked into an empty
directory, nothing in it installed or run, and the one file copied out. The SHA-256 of each file here equals the
file inside the tarball.

| File here | Package | Version | Licence | Source file in the tarball | SHA-256 |
|---|---|---|---|---|---|
| `markdown-it.esm.min.js` | `markdown-it` | 15.0.3 | MIT (`LICENSE-markdown-it.txt`) | `package/dist/browser/markdown-it.esm.min.mjs` | `d5432491790141da046b1197353705db03264f40b5727f3b4b591f5aba193e30` |
| `purify.es.js` | `dompurify` | 3.5.0 | MPL-2.0 OR Apache-2.0 (`LICENSE-dompurify.txt`) | `package/dist/purify.es.mjs` | `5e8c53cd086a012531fc754ee6a7ad7a02e8a06fc4dadd805b912e128c3f6c58` |
| `katex.min.js` | `katex` | 0.19.1 | MIT (`LICENSE-katex.txt`) | `package/dist/katex.min.js` | `fa140498b8cfc8302cbe5e7cb1bdbc1f952bc38b3fa258ede09e73edbf9a74bc` |
| `noto-sans-math.woff2` | `@fontsource/noto-sans-math` | 5.3.0 | OFL-1.1 (`LICENSE-noto-sans-math.txt`) | `package/files/noto-sans-math-latin-400-normal.woff2` | `c39a9444f95747345dcbde1032ec0ea2af1db63dccf53a31b38a957bdcf4a01f` |

The tarballs: `markdown-it-15.0.3.tgz` SHA-256
`98a7453983ab0e268c17dbd5260bf7190ba46b4cca912327fc1c1a2578e4b56d`; `dompurify-3.5.0.tgz` SHA-256
`faa5f2bfe2814384b83d6edb4ed66812fbfdb2a654b4d59edd4b12304058ec20`; `katex-0.19.1.tgz` SHA-256
`24da5a599eb2fcede2e270b99a6ff48bca816beecc95feeb84e8cccbd1bb34fd`; `noto-sans-math-5.3.0.tgz` SHA-256
`8f6894fffd5863699e279c669d6eae9d3a1218cc9e20aed84efb64a98aee03d8`.

## Licences of the packages inside `markdown-it.esm.min.js`

The bundle contains the five packages that markdown-it's `package.json` declares as dependencies. Which version of
each was bundled is not recorded in the bundle. Each licence file here is the package's own, copied unchanged on
2026-12-31 out of the newest version that the declared range allows, fetched and checked in the same way.

| File here | Package | Declared range | Version it is from | Licence | Source file in the tarball |
|---|---|---|---|---|---|
| `LICENSE-mdurl.txt` | `mdurl` | ^2.1.0 | 2.1.0 | MIT | `package/LICENSE` |
| `LICENSE-linkify-it.txt` | `linkify-it` | ^6.1.0 | 6.1.3 | MIT | `package/LICENSE` |
| `LICENSE-uc.micro.txt` | `uc.micro` | ^3.0.0 | 3.0.0 | MIT | `package/LICENSE.txt` |
| `LICENSE-punycode.js.txt` | `punycode.js` | ^2.3.1 | 2.3.1 | MIT | `package/LICENSE-MIT.txt` |
| `LICENSE-entities.txt` | `entities` | ^8.1.0 | 8.1.0 | BSD-2-Clause | `package/LICENSE` |

Their tarballs, with SHA-256 and the registry's integrity value:

- `mdurl-2.1.0.tgz`: `23fc27c3d70e776c3aa40ec019c2be21ef43ed33b73f8476ada8715c5aabd11d`,
  `sha512-1+HBaOx0zi/dQWht8rNv9MYf9qqpqL/kxI0hXImU6Y547zM6Sni8BQibt7ifgMcYtQg41ao3Ivd6cnSM86inpg==`
- `linkify-it-6.1.3.tgz`: `d3f493dc38a870d6589a12bdfe61025b4d7137b01f1e41e191f17cba87f5ce9d`,
  `sha512-yHcxDqYLKH1zUtGzqWti7aIGCwT5urnngD8wAiVsy8MV/xNobpxs9hHORUta9rG8+H9XZzszA8hs9rOlGNGeCA==`
- `uc.micro-3.0.0.tgz`: `23a2704905d2f7a773f89c97be1102a4a2eb3a69b58c0e8c326a649c75552981`,
  `sha512-U3PppEkleoTnIfi8BozMx3yju3qc/L6SwqWo2Sw+54PX+PX0q9I+r1Um5HCmqD7n9VDX5/v3vQH/AjA6deDdtw==`
- `punycode.js-2.3.1.tgz`: `8768d89aa6359164220014ba575e1464e3ddff11bedff1cc268e39a21f7324a8`,
  `sha512-uxFIHU0YlHYhDQtV4R9J6a52SLx28BCjT+4ieh7IGbgwVJWO+km431c4yRlREUAsAmt/uMjQUyQHNEPf0M39CA==`
- `entities-8.1.0.tgz`: `e9a27d66db0d0a6f2d76454219d94f5729ae2a29f08ab06c92e5f6eaa37cbe68`,
  `sha512-kxL7msIffSuh9aaFAMD7rxAIuTRMAHMeBtgHW2yUdWw732ZNh4MehkF2gdjvtdmikkaIP9bFDDJOPlsvm7avrA==`

## What each is for, and what was left behind

- `markdown-it.esm.min.js`: the Bot's Markdown to an HTML string (`js/markdown.js`). An ES module, renamed from
  `.mjs` so that any static server sends it with a JavaScript MIME type. The bundle contains its five dependencies;
  their licences are below.
- `purify.es.js`: DOMPurify, the sanitiser every rendered message goes through (`js/sanitize.js`). An ES module,
  renamed likewise.
- `katex.min.js`: formulas to MathML (`js/math.js`). A classic (UMD) script that sets `window.katex`; `index.html`
  loads it with `defer` before the modules. KaTeX's own CSS and fonts are not vendored: they serve its HTML output,
  which needs inline style attributes that the page's Content-Security-Policy forbids; the page uses the MathML output
  only. Its `mhchem` extension (chemistry, `\ce`) is not vendored: the console has no use for it.
- `noto-sans-math.woff2`: Noto Sans Math as packed by Fontsource. It has the OpenType `MATH` table that Chromium's
  MathML layout needs for radicals, big operators and stretchy brackets.

The markdown-it and DOMPurify files end with a `sourceMappingURL` comment; the map files are not vendored, so developer
tools may log a missing map. That is harmless.

MathML needs Chrome 109, Safari 14.1 or Firefox; on an older browser a formula shows as its characters in a row.

To update: fetch the new tarball from the registry into a new empty directory, check it against the registry's
integrity value, unpack it there without installing or running anything, copy the same file here, update this table
(`sha256sum`) and the licence file (for markdown-it also its dependencies' ranges and licences), and run the page's tests (`console/pagedev/tests/static_lint.test.mjs` compares
the hashes with this table).
