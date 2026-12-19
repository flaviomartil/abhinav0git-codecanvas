# codecanvas

A live, Figma-style canvas of a codebase. Each file is a frame, and each function, class, method and constant in it is
a card. Arrows show calls, constant reads, instantiation, inheritance and decorators across files. The canvas updates
while you code.

Project page: https://abhinav0git.github.io/codecanvas/ · Want to help? See [CONTRIBUTING.md](CONTRIBUTING.md).

## Install (once per machine)

```bash
git clone https://github.com/abhinav0git/codecanvas && cd codecanvas
uv tool install --editable .
# or: pip install -e .
```

## Use in any repo

```bash
cd /path/to/repo
codecanvas init      # optional: writes .codecanvas.toml (include / exclude / source roots)
codecanvas serve     # opens http://127.0.0.1:7777 and watches files
codecanvas stats     # how many calls were resolved, broken imports, parse errors
codecanvas build -o graph.json   # one-off graph export
```

Per-repo state (saved frame positions) lives in `.codecanvas/`; add it to `.gitignore` or commit `layout.json` to
share positions.

## Canvas

Navigation works like Excalidraw:

| Action | Input |
| --- | --- |
| Pan | two-finger scroll, Space + drag, middle-button drag, or drag empty canvas |
| Zoom | pinch, or ⌘/Ctrl + scroll |
| Zoom in / out / 100% | ⌘/Ctrl + `=` / `-` / `0` |
| Fit everything / fit selection | ⇧1 / ⇧2 |
| Search | ⌘K, arrow keys, Enter |
| Trace a card's connections | click it (Esc or click empty canvas to clear) |
| Peek at connections without selecting | hold ⌥ while hovering |
| Read code that is too small on screen | rest the pointer on it (**Peek** in the toolbar or `P` turns this on and off) |
| Trace a function: callers, its code, what it runs in order | select it, then **Trace** or `T` |
| Step back / forward through what you traced | ⌘[ / ⌘] (or ← / → while the trace is open) |
| Play a flow from a main, route or test | **Flows** in the toolbar |
| Jump between folders, files and code | **Folders / Files / Code** in the toolbar |
| See what a folder depends on and what uses it | click its name on the map |

- moving the mouse never highlights anything on its own
- lines always leave a card on its right edge and arrive on the left, so left = callers, right = what it uses. While a
  card is traced, orange lines are what uses it and blue lines are what it uses (small traces get a flowing dash).
  Traced cards that are off screen get a chip at the canvas edge; click it to go there
- the trace dock shows who calls the function (with the exact line), its code with every call numbered in the order
  it happens, and the calls in that order; the same numbers sit on the cards on the canvas. Click anything to step to it
- **Flows** lists every place a run starts: `__main__` blocks and `main()`, route and handler decorators
  (`entrypoint_decorators` in `.codecanvas.toml`) and tests. Picking one draws its call path as numbered steps and plays
  it in the dock, with Prev / Next. Shared helpers are skipped so the story stays about that flow
- **Record a story** (in Flows) turns the cards you click into a named walkthrough saved as JSON in
  `.codecanvas/stories/`; commit the folder to share tours with your team
- at the folder level (Fit, or **Folders**) the code dims and the map shows how folders depend on each other, the
  heaviest links first. Click a folder name to light up its links and list them; nearby folders are listed one by
  one, distant ones as their top folder. A selected file lists the files it uses and the files that use it
- zoomed far out, hover a bundle to see which two files it joins and how many connections it carries; click it for the
  full list
- **Arrange: folders** (the default) lays the repo out like the folder tree: every folder is a labelled box, sub-folders
  nest inside it, and the whole repo packs into a screen-shaped rectangle. Inside a folder, files that call others sit
  before (left of / above) the files they call. **Arrange: connections** groups files by how much they call each other
  instead
- when cards draw their code as grey bars, resting the pointer on one opens a peek: the code around the pointer at full
  size, with long lines wrapped, following the pointer down the card. **Peek** in the toolbar or `P` turns it off
- far out, card and file names grow so they stay readable, and the code is drawn as shapes on shared map tiles, so
  pan and zoom cost the same for 50 files or 500
- drag a frame by its header; positions are saved
- **Layout** in the toolbar saves the current arrangement as a named profile in `.codecanvas/profiles/<name>.json` (switch,
  rename, delete, or make one the repo default there); **Re-layout** restores the default profile, falling back to the
  generated layout. Files added since a profile was saved are placed for you, deleted files are dropped quietly
- the legend (top left) toggles which connection kinds are drawn; imports are off by default
- new, changed and deleted files show up live; references to deleted code turn into red dashed "missing" links

## Development

```bash
uv venv .venv && uv pip install -p .venv -e '.[dev]'
.venv/bin/pytest -q
cd viewer && npm install && npm run build   # writes codecanvas/static/
npm run dev                                 # viewer with hot reload, proxies /api to a running `codecanvas serve`
```

## License

[MIT](LICENSE)
