# StockStream site + replay demo

Deployed to [GitHub Pages](https://puneethkotha.github.io/StockStream/).

```
docs/
├── index.html          # landing page (overview + evidence)
├── styles.css          # landing styles
├── script.js           # landing enhancements
└── demo/               # client-side replay terminal (no backend)
    ├── index.html
    ├── demo.css
    ├── demo.js
    └── replay_data.json  # recorded corpus + real detector output
```

## Local preview

```bash
python -m http.server 8000 --directory docs
# landing: http://localhost:8000/
# replay:  http://localhost:8000/demo/
```

The replay reads `demo/replay_data.json` entirely client-side. Regenerate it from
the corpus with `python bench/build_demo_data.py`.
