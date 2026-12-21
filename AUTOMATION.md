# Automatic standings updates

A GitHub Actions job (`.github/workflows/update-standings.yml`) keeps the site's
`standings.json`, `overall.json` and `winnings.json` up to date, so no computer
needs to be on. It runs every 5 minutes during game windows, reads two Yahoo
pages (Group Picks and Overview) and commits the files only when something
changed. It never changes anything on Yahoo.

## One-time setup: give the job a Yahoo session

The group's pages are only visible to a signed-in member, so the job needs your
Yahoo sign-in cookies. Your password is never stored.

1. On a computer, open Chrome, Edge or Firefox and sign in to Yahoo. Open
   https://football.fantasysports.yahoo.com/pickem/4668/grouppicks and check the
   table shows.
2. Install the **Cookie-Editor** browser extension. On that Yahoo tab, open it and
   choose **Export → JSON**. This copies the cookies.
3. In this repository on GitHub go to **Settings → Secrets and variables →
   Actions → New repository secret**. Name: `YAHOO_COOKIES`. Paste, and save.
4. Go to **Actions → Update pick'em standings → Run workflow** to test it. A green
   run means it worked. Its log shows what it read and what changed.

Treat that secret like a password: it is a signed-in Yahoo session. GitHub keeps
it encrypted, hides it in logs and does not give it to forks or pull requests,
but anyone you give write access to this repository could use it.

Signing out of Yahoo in that browser ends the session, and the job stops
working. Close the tab instead of signing out.

## When it stops working

If Yahoo's session expires (every few weeks, or sooner if Yahoo is suspicious of
a sign-in from GitHub's servers), the job opens an issue in this repository
titled **"Pick'em standings: Yahoo sign-in needed"**. GitHub emails you about it.
Repeat steps 1–3 to replace the secret, run the workflow once, then close the
issue.

A failed accuracy check opens **"Pick'em standings: check failed"** instead, and
nothing is written for the part that failed (a failed season check still lets
the weekly table update).

## Checks it makes before writing

- The weekly table must list exactly 43 entries, and every entry's Yahoo point
  total must equal the sum of its correct picks.
- Each game must have one consistent winner.
- The season table must list 43 entries, all with the same number of games,
  sorted by points, and its average must match Yahoo's Group Average.
- If a check fails, it reloads once and retries before giving up.

## Tied games

Yahoo leaves every pick on a tied game unmarked, so on its own the job would
treat the game as still open. For any locked game with no winner, the job asks
ESPN's public scoreboard whether it ended in a tie. If it did, the game is
recorded as decided with winner `TIE`: it counts as neither a win nor a loss for
anyone, and the page shows it as "Tie". If ESPN can't be reached, the job
carries on as before and checks again on its next run.

## Schedule

GitHub schedules run in UTC and may start a few minutes late. Windows:
16:00–23:59 UTC on Fri/Sat/Sun, and 00:00–05:59 UTC on the morning after
Thu/Fri/Sat/Sun/Mon games. The job stops after 2027-01-10 (`LAST_DAY`).
To stop it sooner: **Actions → Update pick'em standings → ⋯ → Disable workflow**.

## Changing the page

When you change `index.html`, also change the `<meta name="build" content="...">` value near the top (any new text, e.g. the date plus a number). Installed home-screen apps check it when they refresh and load the new page by themselves.
