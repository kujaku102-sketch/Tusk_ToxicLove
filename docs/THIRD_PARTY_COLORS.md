# 文字の配色（src/js/syntax.js）の出どころ

TTL の「文字の配色」は、下のエディタ配色から **色の値だけ** を拾って並べ直したもの。テーマのファイル・名前の付いた
アセットは同梱していない。名前はそれぞれの配色を指すために使っている。どれも MIT ライセンス。

| TTL での名前 | 元 | ライセンス | 著作権者 |
|---|---|---|---|
| Dark+ / Light+ | Visual Studio Code の同梱テーマ（extensions/theme-defaults） | MIT | © Microsoft Corporation |
| Monokai | Visual Studio Code の同梱テーマ（extensions/theme-monokai。元の配色は Wimer Hazenberg） | MIT | © Microsoft Corporation |
| Dracula | dracula/visual-studio-code | MIT | © Dracula Theme |
| One Dark | Atom の one-dark-syntax | MIT | © GitHub Inc. |
| Solarized Dark / Light | altercation/solarized | MIT | © Ethan Schoonover |
| GitHub Light / Dark | primer/github-vscode-theme | MIT | © GitHub Inc. |
| Nord | nordtheme/visual-studio-code | MIT | © Arctic Ice Studio / Sven Greb |

MIT ライセンスの本文：

> Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
> documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
> rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit
> persons to whom the Software is furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
> Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
> WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
> COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
> OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

## 仕組み（短く）

* 設定：settings.json の `gui.syntax = {"preset": null | "dark_plus" …, "colors": {"link": "#rrggbb", …}}`。全体だけ。
* `preset: null`（設定画面の —）は今までどおり：エディタはトーク画面の形に合わせる（毒パープルなら暗く）。
* 配色を選ぶと、エディタ（Monaco）・Markdown プレビュー・チャットの `code`／```ブロック```／URL／**強調** がその色になる。
  枠・吹き出し・画面効果はトーク画面のまま（毒パープルとはぶつからない）。
* 吹き出しの上で読めない色（コントラスト比 3 未満）の URL・強調は、吹き出しの文字色に戻す（下線は残る）。
* キャラが話したコード・URL は、履歴の発言に `atts`（kind / preview / language / label / at）として残る。
  文脈・記憶には入れない（今までどおり話した言葉だけ）。
