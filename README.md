# pgeye

The postgres dashboard you've always wanted, now hosted or self-hosted.

Check out [pgeye.com][] for the commercial product.

## Quickstart

Instantly bootstrap the dev server, including 24 hours of sample data:

```sh
make demo
```

Public hosting and dev-side documentation are still essentially nonexistent -
PRs welcome! Good place to start is the Makefile.

## Screenshots

### Server Overview

At-a-glance overview of every key health metric for your server.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/marketing/static/marketing/images/screenshot-overview-dark.png">
  <img src="apps/marketing/static/marketing/images/screenshot-overview.png" alt="Overview page">
</picture>

### Query Monitoring

Instantly identify troublesome queries at any point in time. Tracks detailed
information on per-query IO usage, CPU time, cache hits, disk spills, WAL cost,
and much more.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/marketing/static/marketing/images/screenshot-queries-dark.png">
  <img src="apps/marketing/static/marketing/images/screenshot-queries.png" alt="Queries page">
</picture>

### Query Lab

Explore the plan PostgreSQL chooses for your SQL using the schema and statistics
from your database. Try a hypothetical index or change a table's row count to see
how the plan and its estimated cost change.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/marketing/static/marketing/images/screenshot-query-lab-dark.png">
  <img src="apps/marketing/static/marketing/images/screenshot-query-lab.png" alt="Query Lab shows the Sort step in a plan for recent order items and highlights its ORDER BY clause">
</picture>

### Time Range Comparison

Side-by-side comparison of any metric across any two points in time. See
exactly how your database's behavior changed between deployments, version
upgrades, configuration changes, etc.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/marketing/static/marketing/images/screenshot-compare-dark.png">
  <img src="apps/marketing/static/marketing/images/screenshot-compare.png" alt="Top queries for the last hour compared with the hour before">
</picture>

### Advisor

A comprehensive advisor finds issues before your customers do, with more than
50 checks: sequence exhaustion, unindexed foreign keys, vacuum backlog,
wraparound risk, slots retaining WAL, and much more.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/marketing/static/marketing/images/screenshot-advisor-dark.png">
  <img src="apps/marketing/static/marketing/images/screenshot-advisor.png" alt="Advisor page">
</picture>

### Connection Monitoring

With Postgres, connections are a precious and limited resource. Track
misbehaving clients, leaking connections, spikes from background workers, or
any other connection.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/marketing/static/marketing/images/screenshot-backends-dark.png">
  <img src="apps/marketing/static/marketing/images/screenshot-backends.png" alt="Backends page">
</picture>

### Lock Analysis

The full blocking chain behind every lock wait, down to the query each session
was running - at any point in time.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/marketing/static/marketing/images/screenshot-locks-dark.png">
  <img src="apps/marketing/static/marketing/images/screenshot-locks.png" alt="Locks page">
</picture>

### Table Monitoring

See how every table is growing and how it is actually being accessed,
alongside the queries that touch it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/marketing/static/marketing/images/screenshot-tables-dark.png">
  <img src="apps/marketing/static/marketing/images/screenshot-tables.png" alt="Tables page">
</picture>

### Index Usage

Track every index at a glance - growth over time, bloat, IO usage, unused
indexes, total and individual partition cost, and much more.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/marketing/static/marketing/images/screenshot-indexes-dark.png">
  <img src="apps/marketing/static/marketing/images/screenshot-indexes.png" alt="Indexes page">
</picture>

### Vacuum Monitoring

See which tables autovacuum is keeping up with and which it is not. When
cleanup stalls, find what is holding back the xmin horizon. Track current and
recent vacuum runs including progress.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/marketing/static/marketing/images/screenshot-vacuum-dark.png">
  <img src="apps/marketing/static/marketing/images/screenshot-vacuum.png" alt="Vacuum page">
</picture>

### I/O Analysis

Identify exactly where your IO usage is coming from no matter the source -
queries, indexes, vacuums, background backends, the WAL and more. The perfect
tool for IOPS woes.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/marketing/static/marketing/images/screenshot-io-dark.png">
  <img src="apps/marketing/static/marketing/images/screenshot-io.png" alt="I/O page">
</picture>

### Replication Monitoring

Lag for every replica. Instantly know when a slot is retaining WAL or a standby
drops out of sync.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/marketing/static/marketing/images/screenshot-replication-dark.png">
  <img src="apps/marketing/static/marketing/images/screenshot-replication.png" alt="Replication page">
</picture>

## LLM Usage & Contributions

LLM use is allowed, but you are always personally responsible for your
code. Low-quality PRs that have obviously not had any human eyes on them or are
of an unreviewable size and scope will be immediately closed.

## License

pgeye is licensed under the [Functional Source License](https://fsl.software/),
[FSL-1.1-MIT](LICENSE.md). You can run, modify and self-host it for any purpose
other than offering a competing commercial product or service. Each release
becomes available under the MIT license two years after it is published.


[pgeye.com]: https://pgeye.com
