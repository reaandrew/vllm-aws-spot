#show link: set text(fill: rgb("#1a56a0"))
#show figure.where(kind: table): set align(left)
#show figure.where(kind: table): set block(breakable: true)
#show table: set par(justify: false)
#show table: set text(size: 9pt, hyphenate: false)
#show table.cell.where(y: 0): strong
#show heading.where(level: 1): it => { if it.outlined { pagebreak(weak: true) }; it }
