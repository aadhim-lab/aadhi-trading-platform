# 0031: News is headlines and links from a source whose terms allow them

Status: Accepted

## Context

Version 3.0 lists news among the market intelligence a user sees for an instrument
(section 1.1) and forbids unauthorised scraping and showing data a provider's terms do not
allow (section 14). The beta has no budget for a paid feed.

Sources looked at on 23 December 2026:

| Source | What its published terms say | Used |
|---|---|---|
| GDELT Project article search | Free for any use, including commercial use and redistribution, with a citation to the GDELT Project and a link to its website | Yes |
| Exchange websites (NSE, BSE) | Announcements and pages may not be reproduced or redistributed without a licence | No |
| Regulator website (SEBI) | Reproduction only after permission is asked for and given | No |
| Publishers' own feeds | Each has its own terms, mostly personal use only | No |
| Paid news feeds | A contract and a fee | No |

## Decision

1. `listNews` answers, for one instrument, up to 50 recent headlines. Each is the
   publisher's headline, the publisher's domain, a link to the article on the publisher's
   site, and when the source first saw it. No article text and no images are copied, stored
   or loaded. Reading the article happens on the publisher's own site.
2. The only source is the GDELT Project's article search, read with one anonymous request.
   Every answer carries the citation and link its terms ask for, and every screen that
   shows headlines must show that citation.
3. It is off unless `AADHI_DATA_NEWS_ENABLED=true`. The owner switches it on after reading
   the source's terms once more on the day, because terms change and this record is not
   legal advice.
4. Simulated instruments are fictional and have no news. Nothing is invented for them. An
   instrument known only by its ticker (registered from a user's file) is not searched,
   because a bare ticker matches unrelated words.
5. Headlines are third-party text. They are cleaned of control and formatting characters,
   cut to 300 characters and passed on as plain text; links must be plain `http` or `https`
   links to a named host. Screens must show a headline as text, never as markup, and open
   links in a new context without passing a referrer.
6. Nothing in the platform acts on a headline. No signal, risk check or order reads this
   operation. If a later feature wants to (for example the AI assistant summarising news),
   it must treat headlines as untrusted input and gets its own decision record.
7. The source is asked at most once every six seconds across the whole service, and an
   answer is kept for 15 minutes. When the source fails, the last answer is shown for up to
   six hours with the time it was read; after that the answer is "unavailable". Failures
   back off from 30 seconds up to 15 minutes.

## Consequences

- News is thin: a headline search by company name, not a curated company feed. A headline
  can be about another company with a similar name. The screen should say "found by
  search".
- There are no exchange announcements, results calendars or filings. Those need a licence.
- The adapter was written against the source's documentation, because the build machines
  cannot reach it. One check on the server is needed before it is switched on.
- If the source changes its terms, switch the setting off; nothing else depends on it.
