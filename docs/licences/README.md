# Licences and dependencies

`dependencies.csv` lists everything other people wrote that this product uses: the packages of
the three lock files and the container images. It gives the version, the licence and whether it
reaches the server or a person's device (`product`) or only builds and tests it
(`development`). It is a record for a lawyer to review, not legal advice.

After a change of dependencies run `make licences` (it needs the Python, JavaScript and Flutter
packages installed) and commit the file. A test on every pull request (AT-09.10) refuses a
package that is missing here, and a licence that is neither on the list of permitted licences
nor accepted by name, with the reason, in `tools/licences.py`.

What was accepted by name, and why it matters:

- **LGPL** (`psycopg`, the image library behind Next.js) and **MPL** (`certifi` and some build
  tools): used unmodified. A change to one of them would have to be published.
- **Timescale License** (the database image on the server): allows our use inside our own
  service, not selling the database itself as a service. The plain PostgreSQL image is the way
  out if that ever changes.
- **Redis 7.4** and **Redpanda** (both on the server): source-available with the same kind of
  limit: use inside our own service is allowed, selling them as a service is not. Valkey and
  Apache Kafka are open-source replacements for the two if that ever changes.

What this register does not settle, and who does:

- **Our own code** has no licence file, so nobody is given a right to use it, although the
  repository can be read by anyone. The owner decides whether it stays public.
- **The name and logo** need a trademark search by a professional before launch.
- **Market data** is licensed separately; what may be shown is in
  [ADR 0015](../adr/0015-market-data-sources-and-the-synthetic-market.md).
