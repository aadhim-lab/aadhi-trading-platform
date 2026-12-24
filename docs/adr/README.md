# Decision records

One file per architecture decision, numbered in order. A record is short: the context, the
decision, and what follows from it. Accepted records are not edited; a later record
supersedes them and says so.

This folder is the index. The file name carries the number and the subject, and the first
line of the file is the title. There is no list to keep here, so two records written at the
same time do not meet in one file. `make decisions` prints the list.

To add one, take the next free number, copy the shape of any record and give it a status:
`Accepted`, `Superseded by NNNN` or `Proposed`. `tests/guards/test_decisions.py` refuses a
number that is taken twice, a missing title and a missing status.
