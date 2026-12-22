# A person joins, moves or leaves

Everything follows from `company/people.yaml`. Change it, look at the plan, apply it.
On the server `officeit` runs in the app's container: `docker compose exec app officeit ...`.
The running service notices a changed file by itself.

## Joins

1. Add a line with their login, name, role, manager, first day, extension and work mobile. The
   next free extension is the one after the department's last; 101 to 104 and 112 are refused.
2. `officeit people plan --on 2027-01-12` shows what will happen on that day.
3. On their first day: `officeit people apply`. It prints a first Google password, once. Give it
   to them in person or by phone, not by email.
4. Do what `officeit tasks list` asks for in NetHunt and Finmap, and confirm each with
   `officeit tasks done NUMBER`. With a help desk each task is a ticket in GLPI too, and solving it
   there is enough.
5. Prepare a computer: `officeit desk kit LT-014 maksym.rudenko`, then the steps in its
   `README.txt`. The task closes once GLPI shows a computer that belongs to them.
6. `officeit phones password 205` for their softphone, and `docs/uk/first-day.md` for the rest.

## Changes role

Change `role`. The plan moves the account, swaps the groups and asks for new access in NetHunt.

## Leaves

1. Set `end` to the last working day. Do not delete the line: without it nobody will be told that
   the account is still open.
2. The day after, `officeit people apply`. For somebody who has to go at once, set `end` to
   yesterday.
3. Confirm the manual tasks and collect what the task about equipment lists. It closes when GLPI
   no longer shows anything as theirs, so take each item off their name there.
4. `officeit people review` must not mention them.

Google keeps a suspended account's mail. Hand the mailbox over and delete the account when the
company's retention time has passed; the tool never deletes one.

## The first run in an existing company

NetHunt and Finmap do not show their users through an API, so the tool cannot see who has access
from before. The first plan asks for access for everybody. Compare each task with the user list
in the program itself, remove whoever should not be in it, and confirm the task.

## When a plan is refused

`the plan closes access for 3 people` means more leavers than one run may close. If they
are all real, `--max-closures 3`. If not, the file is damaged: `git diff company/people.yaml`.
