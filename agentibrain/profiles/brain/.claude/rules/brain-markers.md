---
description: The four marker kinds, their form and attributes, and how many a session writes
---
# Brain Markers

HTML comments auto-captured for flow insights; `brain_ingest` for documents.

```markdown
<!-- @lesson -->
psycopg2 connections are not thread-safe — use ThreadedConnectionPool.
<!-- @/lesson -->

<!-- @signal severity=warning source=deploy -->
publisher-0 restarted 3 times in 10 minutes after the image bump.
<!-- @/signal -->
```

Same form for `@decision date=YYYY-MM-DD` and `@milestone status=done scope=<area>`.

`@lesson`=nontrivial fix/pattern. `@decision`=architectural choice+trade-off, never relitigated. `@milestone`=complete validated work, not a commit. `@signal` severities `nuclear`·`critical`·`warning`·`info`·`resolved`; credential exposed → `nuclear`,`source=security`,immediately.

One insight per marker, five per session maximum.
