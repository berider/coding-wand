# Vendored files

Each copied unchanged out of an npm package's published tarball (fetched from the npm registry: the first four on
2026-11-27, those of `pdfjs-dist` and `mammoth` on 2027-01-02). How: each tarball was checked against the registry's integrity value, unpacked into an empty
directory, nothing in it installed or run, and the files named here copied out. The SHA-256 of each file here equals the
file inside the tarball.

| File here | Package | Version | Licence | Source file in the tarball | SHA-256 |
|---|---|---|---|---|---|
| `markdown-it.esm.min.js` | `markdown-it` | 15.0.3 | MIT (`LICENSE-markdown-it.txt`) | `package/dist/browser/markdown-it.esm.min.mjs` | `d5432491790141da046b1197353705db03264f40b5727f3b4b591f5aba193e30` |
| `purify.es.js` | `dompurify` | 3.5.0 | MPL-2.0 OR Apache-2.0 (`LICENSE-dompurify.txt`) | `package/dist/purify.es.mjs` | `5e8c53cd086a012531fc754ee6a7ad7a02e8a06fc4dadd805b912e128c3f6c58` |
| `katex.min.js` | `katex` | 0.19.1 | MIT (`LICENSE-katex.txt`) | `package/dist/katex.min.js` | `fa140498b8cfc8302cbe5e7cb1bdbc1f952bc38b3fa258ede09e73edbf9a74bc` |
| `noto-sans-math.woff2` | `@fontsource/noto-sans-math` | 5.3.0 | OFL-1.1 (`LICENSE-noto-sans-math.txt`) | `package/files/noto-sans-math-latin-400-normal.woff2` | `c39a9444f95747345dcbde1032ec0ea2af1db63dccf53a31b38a957bdcf4a01f` |
| `pdf.min.js` | `pdfjs-dist` | 6.5.438 | Apache-2.0 (`LICENSE-pdfjs-dist.txt`) | `package/legacy/build/pdf.min.mjs` | `522ad2c83bc8a0010e7f0cc60d0892b77c8d2bf2c9702dc12288311d94270f42` |
| `pdf.worker.min.js` | `pdfjs-dist` | 6.5.438 | Apache-2.0 (`LICENSE-pdfjs-dist.txt`) | `package/legacy/build/pdf.worker.min.mjs` | `b4c8353ded0d88d2e2009574a29eb4e0c3ff7e942ecdf51ef5f71566a9667f31` |
| `jbig2_nowasm_fallback.js` | `pdfjs-dist` | 6.5.438 | Apache-2.0 (`LICENSE-pdfjs-jbig2.txt`) and BSD-3-Clause (`LICENSE-pdfium-jbig2.txt`) | `package/wasm/jbig2_nowasm_fallback.js` | `70150223396487e1ccfef7eac61fc780074ad7fcc9e843b702a8a3bc23107494` |
| `openjpeg_nowasm_fallback.js` | `pdfjs-dist` | 6.5.438 | BSD-2-Clause (`LICENSE-pdfjs-openjpeg.txt`) and BSD-2-Clause (`LICENSE-openjpeg.txt`) | `package/wasm/openjpeg_nowasm_fallback.js` | `2855f1590e7fd7abbbf204cd13a5c09d30c92fe2c9313fb72b64aa763fe8b4f3` |
| `mammoth.browser.min.js` | `mammoth` | 1.13.1 | BSD-2-Clause (`LICENSE-mammoth.txt`) | `package/mammoth.browser.min.js` | `766d130ab1feed41391ca340ac880f04452688d435d696859b9e2f5c8bbbc10e` |

The tarballs: `markdown-it-15.0.3.tgz` SHA-256
`98a7453983ab0e268c17dbd5260bf7190ba46b4cca912327fc1c1a2578e4b56d`; `dompurify-3.5.0.tgz` SHA-256
`faa5f2bfe2814384b83d6edb4ed66812fbfdb2a654b4d59edd4b12304058ec20`; `katex-0.19.1.tgz` SHA-256
`24da5a599eb2fcede2e270b99a6ff48bca816beecc95feeb84e8cccbd1bb34fd`; `noto-sans-math-5.3.0.tgz` SHA-256
`8f6894fffd5863699e279c669d6eae9d3a1218cc9e20aed84efb64a98aee03d8`; `pdfjs-dist-6.5.438.tgz` SHA-256
`7461aefcd27c4ef0dd76f9ca5760f09466eb6b3f934432670c12132e7b3d6faa`,
`sha512-vg8Pw1x+AFKy4AMDvhuWl5cOYV8d698UoEANoFFhc79hqXDnZQqnOXoxw3HG907WHOg1JYOvLhP756boddFxpA==`; `mammoth-1.13.1.tgz` SHA-256
`1cd9a789b525f3e1ea57a1d3a0f7362170378dc784762d728d6e4a4ea7ac1395`,
`sha512-DfEUYgI3VP4nJtY8zcW+0+u1yHC2lthlfLYVPDQHQhISwGIqHZiBqIvdMBNOslADb0PHipJG7IvhFe6snZlAuw==`.

## `cmaps/`

Out of the same `pdfjs-dist-6.5.438.tgz`, `package/cmaps/`, each under its own name: Adobe's tables from the codes of a
PDF's text to the characters of a Chinese face, which pdf.js reads for a PDF that does not hold its fonts (licence
BSD-3-Clause, `LICENSE-cmaps.txt`). Those of simplified (GB1) and traditional (CNS1) Chinese that PDFs name; the package's
others (Japanese, Korean, rarer ones) are not here: such a PDF's text then stays blank unless it holds its fonts.

| File | SHA-256 |
|---|---|
| `cmaps/Adobe-CNS1-UCS2.bcmap` | `e665837f2197c6bd08cd8955ad4d6932cee2398e2e328b25b00e6bfb3bd72af9` |
| `cmaps/Adobe-GB1-UCS2.bcmap` | `20507620260c0c935c35afc1e70e5888aa7125d5ec7ffc03cef1959feb2c1641` |
| `cmaps/B5pc-H.bcmap` | `bab6028aead1d6149400e904ab10cfd319082d826473ed4c582c8eeed920f17e` |
| `cmaps/B5pc-V.bcmap` | `41543142b9767f3b76133899fc8453282b01ad3c653acaeea42d78c5a7d08c63` |
| `cmaps/ETen-B5-H.bcmap` | `87ee6b3f5bfda5fe26fa35431264c7d73070d10dbbf398a75185d63ae322c18d` |
| `cmaps/ETen-B5-V.bcmap` | `47dc0d2c21e3bde317947aec1675ceabc1d5460a60bf9c24334b8c407a17172c` |
| `cmaps/ETenms-B5-H.bcmap` | `d5f5a73da4173b7da9a3a20e16f26f9cd5d12deb1553409919e0cec6fd37fdee` |
| `cmaps/ETenms-B5-V.bcmap` | `18252fca90f472f479af1bddd60d6ab51c8e1b55dcf6845951426504934543e0` |
| `cmaps/GB-EUC-H.bcmap` | `928bad06fd84a48f5ba7150d7716609119fb660f2aaa73eccad81ddab9b9d203` |
| `cmaps/GB-EUC-V.bcmap` | `a9ad88ac2479da529b16dc48abc5952332e27bc355335f91df5729a587533324` |
| `cmaps/GBK-EUC-H.bcmap` | `2103fed28650ede096a2281104a1a8a4304dae0db414342c636867522307123b` |
| `cmaps/GBK-EUC-V.bcmap` | `a7fd35dd14d9dbdb955f34e6c0630618b6620dfd09d4283b2f65a65ce77fcaea` |
| `cmaps/GBK2K-H.bcmap` | `3d919ae72af16c5cc6846ec87a4326a9f125e493c59d3628429d35c2c95fe8c4` |
| `cmaps/GBK2K-V.bcmap` | `b927fdfd595c07ce9158bf2ec13f4641b2e83b01c70989dadfabd6ed7c6ac2dc` |
| `cmaps/GBKp-EUC-H.bcmap` | `d15ebd8e81fb4fe8a244f1b1e877922e03500ac69eddf5001093e502430451d2` |
| `cmaps/GBKp-EUC-V.bcmap` | `fdc736d46e642625dccc8ad8c59f2c69fc7db7a13f2e799c6c6b779e707bb97a` |
| `cmaps/GBpc-EUC-H.bcmap` | `3c4a4eb82f05abe51f6650985c630e180438bfdd491318f5d20d2ec29236e1c3` |
| `cmaps/GBpc-EUC-V.bcmap` | `215bdfa2842705624b4cf4cd29b8e3c720f1e192365e0305c11030a424c84d7c` |
| `cmaps/HKscs-B5-H.bcmap` | `08599378f41d96b40537adef6e6edcc4a787bc63f5accf47c026df4905a13914` |
| `cmaps/HKscs-B5-V.bcmap` | `d073542b7dad1c4cbf01c1af5f0cd13218d1281a491956e310c55702fc8705c4` |
| `cmaps/UniCNS-UCS2-H.bcmap` | `779428116752f34e2490a1941d24e4634c71e3c22d053b811d2090ae2fb3c704` |
| `cmaps/UniCNS-UCS2-V.bcmap` | `1e5cc184b850ea44abc2df8ae5674279df668e8edf5e2a1a2ea2bd77adbd280f` |
| `cmaps/UniCNS-UTF16-H.bcmap` | `32ff139b3c7b91d6ad25f994701f3ce7b242906022c418fd73e6493fc228bfe5` |
| `cmaps/UniCNS-UTF16-V.bcmap` | `278eb1e68d1a236c60ef59472cf0176ee0d45f364285e76ca12419a08d46fb9a` |
| `cmaps/UniGB-UCS2-H.bcmap` | `9201569b402e81ad8860650bd86350c4fa28e5dd5971f05fcacaf40f51de18ed` |
| `cmaps/UniGB-UCS2-V.bcmap` | `f10282335e4d64203bc2a653a3a47d745ec76c8ae04549f4d50180c1899be216` |
| `cmaps/UniGB-UTF16-H.bcmap` | `386fd39581245c034da016a92d23f3df1117d169f996100050b264fc09a84e35` |
| `cmaps/UniGB-UTF16-V.bcmap` | `0473cfbba612b92dd9918f0ff8aee9112897c48e0ffdc0eb82da3144ed8ea84a` |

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

## Licences inside the files of `pdfjs-dist`

`pdf.min.js` and `pdf.worker.min.js` are the package's `legacy` build, for browsers up to a few years old: it holds parts of
`core-js` 3.51.0 (MIT, `LICENSE-core-js.txt`, `package/LICENSE` of `core-js-3.51.0.tgz`, SHA-256
`2a7abc3121a44b75acdf02b9bdd7408e22633f70f422fc0bd5b9e00abb17bb31`,
`sha512-7bDKx/5jm5MxzsXxc93g6Z2+4ZsuT/MddrfRmTDJNAkWsYWHU8EVNEsBiIEWnMAMCHMmRfUEjkuo3jeNBOIHRw==`). The two decoders are
compiled from PDFium's JBIG2 and from OpenJPEG; their licence files and that of `cmaps/` are `pdfjs-dist`'s own
(`package/wasm/LICENSE_JBIG2`, `LICENSE_PDFJS_JBIG2`, `LICENSE_OPENJPEG`, `LICENSE_PDFJS_OPENJPEG`; `package/cmaps/LICENSE`).

## Licences of the packages inside `mammoth.browser.min.js`

The package's unminified bundle (`mammoth.browser.js`) names the packages it holds with their versions; JSZip's own bundle
inside it holds four more, of which the newest version in the declared range was taken. Fetched and checked in the same way
on 2027-01-02, only for their licences.

| File here | Package | Where | Version | Licence | Source file in the tarball |
|---|---|---|---|---|---|
| `LICENSE-base64-js.txt` | `base64-js` | named in the bundle | 1.5.1 | MIT | `package/LICENSE` |
| `LICENSE-buffer.txt` | `buffer` | named in the bundle | 4.9.1 | MIT | `package/LICENSE` |
| `LICENSE-dingbat-to-unicode.txt` | `dingbat-to-unicode` | named in the bundle | 1.0.2 | BSD-2-Clause | `package/LICENSE` |
| `LICENSE-ieee754.txt` | `ieee754` | named in the bundle | 1.1.8 | BSD-3-Clause | `package/LICENSE` |
| `LICENSE-immediate.txt` | `immediate` | inside `lie`, ~3.0.5 | 3.0.6 | MIT | `package/LICENSE.txt` |
| `LICENSE-isarray.txt` | `isarray` | named in the bundle | 1.0.0 | MIT | `package/README.md` (its readme, which is where it has it) |
| `LICENSE-jszip.txt` | `jszip` | named in the bundle | 3.7.1 | MIT (or GPL-3.0-or-later; taken under MIT) | `package/LICENSE.markdown` |
| `LICENSE-lie.txt` | `lie` | inside `jszip`, ~3.3.0 | 3.3.0 | MIT | `package/license.md` |
| `LICENSE-lop.txt` | `lop` | named in the bundle | 0.4.2 | BSD-2-Clause | `package/LICENSE` |
| `LICENSE-option.txt` | `option` | named in the bundle | 0.2.4 | BSD-2-Clause | `package/LICENSE` |
| `LICENSE-pako.txt` | `pako` | inside `jszip`, ~1.0.2 | 1.0.11 | MIT AND Zlib | `package/LICENSE` |
| `LICENSE-process.txt` | `process` | named in the bundle | 0.11.9 | MIT | `package/LICENSE` |
| `LICENSE-set-immediate-shim.txt` | `set-immediate-shim` | inside `jszip`, ~1.0.1 | 1.0.1 | MIT | `package/readme.md` (its readme, which is where it names it) |
| `LICENSE-underscore.txt` | `underscore` | named in the bundle | 1.13.1 | MIT | `package/LICENSE` |
| `LICENSE-xmlbuilder.txt` | `xmlbuilder` | named in the bundle | 10.0.0 | MIT | `package/LICENSE` |
| `LICENSE-xmldom.txt` | `@xmldom/xmldom` | named in the bundle | 0.8.6 | MIT | `package/LICENSE` |

Their tarballs, with SHA-256 and the registry's integrity value:

- `base64-js-1.5.1.tgz`: `b1b7a945b52685269083425216d6597e33d97bf21699d656e92fdb3eb5210a85`,
  `sha512-AKpaYlHn8t4SVbOHCy+b5+KKgvR4vrsD8vbvrbiQJps7fKDTkjkDry6ji0rUJjC0kzbNePLwzxq8iypo41qeWA==`
- `buffer-4.9.1.tgz`: `186d0c8a8ded6ded2b5166d90a927d9084dc2d65459c0a349bb040ac2eb389a6`,
  `sha512-DNK4ruAqtyHaN8Zne7PkBTO+dD1Lr0YfTduMqlIyjvQIoztBkUxrvL+hKeLW8NXFKHOq/2upkxuoS9znQ9bW9A==`
- `dingbat-to-unicode-1.0.2.tgz`: `3ff52fb8c0586a748aa11cbbac2f16524cf9971767f06077ff344729a69321c1`,
  `sha512-R0bRerYzy/EZP6QzD3Hkl6JjUDA1Mnn+pd928w0nWjPzihnbAR6dcjGJGiRyznj5E4S1duEKzWrTqw02DPcdzg==`
- `ieee754-1.1.8.tgz`: `a0dd51ee2de6ab8ad452e829ece19bcfc5fdb796502051ec8d533adc9cba1b31`,
  `sha512-/aoyv2Nt7mGLnCAWzE0C1WH9Xd8ZsqR0f4Pjwxputi1JNm01+InyAYQotF4N+ulEIjbEsJo22NOHr+U/XEZ1Pw==`
- `immediate-3.0.6.tgz`: `98c792f39650b00818c05dcc407902034dc4092f368596b37658d44f28739d11`,
  `sha512-XXOFtyqDjNDAQxVfYxuF7g9Il/IbWmmlQg2MYKOH8ExIT1qg6xc4zyS3HaEEATgs1btfzxq15ciUiY7gjSXRGQ==`
- `isarray-1.0.0.tgz`: `e23c76f14f5222e07e39d89858b61e8e33f96956de9e0df3659cbdf8db950c87`,
  `sha512-VLghIWNM6ELQzo7zwmcg0NmTVyWKYjvIeM83yjp0wRDTmUnrM678fQbcKBo6n2CJEF0szoG//ytg+TKla89ALQ==`
- `jszip-3.7.1.tgz`: `7ac88dbebbfb5de3ad37cd263324481f0372210a336d7dd2ede0b186a6eb5b33`,
  `sha512-ghL0tz1XG9ZEmRMcEN2vt7xabrDdqHHeykgARpmZ0BiIctWxM47Vt63ZO2dnp4QYt/xJVLLy5Zv1l/xRdh2byg==`
- `lie-3.3.0.tgz`: `2db8461cd4a10e2fc3588c8c55da34d33465ff81cc19c72416bbcaec7ee6a36e`,
  `sha512-UaiMJzeWRlEujzAuw5LokY1L5ecNQYZKfmyZ9L7wDHb/p5etKaxXhohBcrw0EYby+G/NA52vRSN4N39dxHAIwQ==`
- `lop-0.4.2.tgz`: `d2e7ada3097a8ed7607055f2659763c91e2aad4144acde9c4b8870a4ee36b0d4`,
  `sha512-RefILVDQ4DKoRZsJ4Pj22TxE3omDO47yFpkIBoDKzkqPRISs5U1cnAdg/5583YPkWPaLIYHOKRMQSvjFsO26cw==`
- `option-0.2.4.tgz`: `0c6ef87c6b17166f3b4a926309fcdfe453a2d05e21b443e9d34da8a4a079712b`,
  `sha512-pkEqbDyl8ou5cpq+VsnQbe/WlEy5qS7xPzMS1U55OCG9KPvwFD46zDbxQIj3egJSFc3D+XhYOPUzz49zQAVy7A==`
- `pako-1.0.11.tgz`: `0d4028dc0352a740c30cbfd772917f2744986d42bfa0b06ec7642bffe7ad3941`,
  `sha512-4hLB8Py4zZce5s4yd9XzopqwVv/yGNhV1Bl8NTmCq1763HeK2+EwVTv+leGeL13Dnh2wfbqowVPXCIO0z4taYw==`
- `process-0.11.9.tgz`: `dea1a4481f59f7d837769bc5033fcc7e56aea6669c00640a575f61619c0642ef`,
  `sha512-rBG9LeETmhkfw0lr4dB5y3p5NHQadv2gyr+yPgQ8OebVn9LS4CDL7JW6NCdyeE8lzGkQ+x+lyytd+nC26A1DtQ==`
- `set-immediate-shim-1.0.1.tgz`: `d72d78d5fa9944408bdf30d59140c0298a5673ff30b4ec8597fe2e6bf694d696`,
  `sha512-Li5AOqrZWCVA2n5kryzEmqai6bKSIvpz5oUJHPVj6+dsbD3X1ixtsY5tEnsaNpH3pFAHmG8eIHUrtEtohrg+UQ==`
- `underscore-1.13.1.tgz`: `223b9ca7be6f44992350bce5e1f411225bf4719b5c695970b6b98ac624f63a0a`,
  `sha512-hzSoAVtJF+3ZtiFX0VgfFPHEDRm7Y/QPjGyNo4TVdnDTdft3tr8hEkD25a1jC+TjTuE7tkHGKkhwCgs9dgBB2g==`
- `xmlbuilder-10.0.0.tgz`: `411ae7cbdc686cd51d06ddb635713226b6ba38fa330b0599741a390954a00396`,
  `sha512-7RWHlmF1yU/E++BZkRQTEv8ZFAhZ+YHINUAxiZ5LQTKRQq//igpiY8rh7dJqPzgb/IzeC5jH9P7OaCERfM9DwA==`
- `xmldom-0.8.6.tgz`: `df6fce876473e4582e38d1683876b8a65affb3c635f0dce3d1feb8b5bd3c8836`,
  `sha512-uRjjusqpoqfmRkTaNuLJ2VohVr67Q5YwDATW3VU7PfzTj6IRaihGrYI7zckGZjxQPBIp63nfvJbM+Yu5ICh0Bg==`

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
- `pdf.min.js`, `pdf.worker.min.js`: Mozilla's pdf.js, which draws a PDF's pages (`js/pdfview.js`). ES modules, renamed
  likewise; loaded when a PDF is opened and not in the service worker's list. Left behind: its WebAssembly decoders (the
  page's Content-Security-Policy lets none be compiled), its viewer, its sandbox for a PDF's scripts (none are run), and
  the faces it substitutes for the standard fonts (the device's own are used).
- `jbig2_nowasm_fallback.js`, `openjpeg_nowasm_fallback.js`: its decoders in plain JavaScript of two picture formats that
  scanned PDFs use. The worker imports them by these names out of `wasmUrl`, when a page needs one.
- `mammoth.browser.min.js`: a Word file (.docx) to simple HTML. A classic (UMD) script, loaded by a worker
  (`js/wordworker.js`) when a Word file is opened and not in the service worker's list; what it makes goes through the
  sanitiser like a message.

The markdown-it and DOMPurify files end with a `sourceMappingURL` comment; the map files are not vendored, so developer
tools may log a missing map. That is harmless.

MathML needs Chrome 109, Safari 14.1 or Firefox; on an older browser a formula shows as its characters in a row.

To update: fetch the new tarball from the registry into a new empty directory, check it against the registry's
integrity value, unpack it there without installing or running anything, copy the same file here, update this table
(`sha256sum`) and the licence file (for markdown-it also its dependencies' ranges and licences), and run the page's tests (`console/pagedev/tests/static_lint.test.mjs` compares
the hashes with this table).
