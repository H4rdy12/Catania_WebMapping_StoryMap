# Story content

The narrative lives here, **not** in the map tiles. Map features only carry a
`story_id`; the web app looks the text up at click time. This means you can
rewrite lore without rebuilding tiles, and keep DM-only secrets out of the
player-facing data.

Planned format (a build step will turn these into `web/public/story.json`):

```
story/
├── chapters.yml          # ordered story-map chapters: camera position + text
└── locations/
    └── <story_id>.md     # one file per place, YAML frontmatter + Markdown body
```

See `locations/example-harbour.md` for the shape of a location file.
