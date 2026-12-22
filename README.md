useful-scripts
==============

Assorted collection of misc useful scripts.

* `fix-fb2-notes.py` converts manual footnotes (something like "\[1\] Footnote text") into FB2 footnotes.
* `txt-to-fb2.py` converts a blank-line-separated `.txt` book or a directory of numbered chapter `.txt` files into a validated FictionBook 2.0 `.fb2.zip` (or `.fb2`) with native footnotes, `<subtitle>* * *</subtitle>` scene breaks (including standalone ellipsis lines, dropping trailing ones at chapter end), and `<cite>` system-message blocks.
* `glossary-tool.py` slices, merges, and inspects Markdown translation glossaries (`slice`, `merge`, `stats`) so long web-novel translations only load core entries plus terms matching the current chapter batch.
* `litres-last.py` allows to download the trial version of the latest book in
[LitRes](http://www.litres.ru/) user basket.  Initially it will ask for
a user credentials, but they won't be saved;  special hash will be used
instead.
* `.vimrc` is my ultimate Vim configuration file.
