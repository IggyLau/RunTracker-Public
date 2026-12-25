# RunTracker

A small web app you run yourself. It pulls your runs from Garmin or Strava, checks
them against a training plan, and shows how your running, sleep and heart rate
relate. Your data stays in one file on your computer.

You can try it without any account. A script fills it with made-up data.

![The Lab: easy pace against feels-like temperature, with a fitted trend line and its 95% band](docs/images/lab-regression.png)

## Try it with made-up data

You need Python 3.11 or newer. The commands are for macOS and Linux. On Windows, use
WSL or Docker, because some pages use date formats that Windows doesn't support.

First get the code, one of two ways.

- With git: `git clone https://github.com/IggyLau/RunTracker-Public.git RunTracker`
- Without git: press the green **Code** button on the project's GitHub page, choose
  **Download ZIP**, then unzip it.

Open a terminal in the folder that holds this README and run:

```bash
python3 --version                     # should say 3.11 or newer
python3 -m venv .venv                 # a private place for this app's packages
source .venv/bin/activate             # do this in every new terminal
pip install -r requirements.txt

python docs/demo/seed.py data/demo.db
GARMIN_API_KEY= GOOGLE_CLIENT_ID= DB_PATH=data/demo.db uvicorn app.main:app
```

Open <http://localhost:8000/lab/>. Press Ctrl+C in the terminal to stop.

The two empty settings matter once you have a `.env` file. Without them the app would
sync your real data into the demo. Your numbers will differ a little from the
pictures. The demo always ends today, and the pictures were taken with a different
training plan loaded.

If port 8000 is taken, add `--port 8010` and open that port instead.

## Use it with your own data

The demo lives in `data/demo.db`. Your own data goes in a different file,
`data/tracker.db`, which the app creates empty the first time it starts. Nothing is
copied from the demo.

```bash
cp .env.example .env
chmod 600 .env
uvicorn app.main:app
```

Open <http://localhost:8000>. It works straight away, just with nothing in it. Next,
connect one source of runs. Edit `.env`, save it, and restart the app after each change.

These are the files that make it yours. Git and Docker builds ignore all of them
except the example plan.

| File | What it is |
|---|---|
| `.env` | Your keys and settings |
| `data/tracker.db` | Your runs and nights, and your Garmin, Strava and Google sign-ins |
| `data/my-plan.json` | Your training plan, if you make one |
| `data/plan.json` | The example plan that comes with the app |

### Garmin

1. Create a key at <https://connect.garmin.com/app/settings/personalApiToken>. Garmin
   shows it once.
2. Put it in `.env` as `GARMIN_API_KEY=...`.
3. Set `RUN_HISTORY_START` to the date you want your history to start from.
4. Restart. Opening a page syncs by itself, at most once a minute.

The app only reads. It downloads each run's file, works out the numbers it needs and
throws the file away, so GPS tracks aren't stored.

### Strava

Use Garmin or Strava, not both, or every run shows up twice.

1. Create an API app at <https://www.strava.com/settings/api>. Set the Authorization
   Callback Domain to `localhost`. Strava may ask for a subscription.
2. Put the client ID and secret in `.env` as `STRAVA_CLIENT_ID` and
   `STRAVA_CLIENT_SECRET`.
3. Set the start date in your plan (see below). Strava sync only fetches runs from that
   date on.
4. Restart, press **Connect Strava** and approve. Press **Sync Strava** after new runs.

Read Strava's API agreement. It limits how long you can keep data and doesn't allow
sending it to AI tools. The app deletes raw Strava data after `RAW_RETENTION_DAYS`.

### Fitbit sleep and heart rate, through Google Health

1. Link your Fitbit in the Google Health app on your phone.
2. Follow <https://developers.google.com/health/setup> to create an OAuth client of
   type Web Server. Add yourself as a test user, and add `https://www.google.com` as a
   redirect URI.
3. Put the ID and secret in `.env` as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`.
   Delete the `client_secret_*.json` file Google gave you.
4. Restart, open **Health** and press **Connect Google**. You land on google.com with a
   long address. Copy it and paste it into the Health page within a few minutes.

While your Google project is in testing mode, this login lasts 7 days.

### All settings

| Setting | Default | Use |
|---|---|---|
| `APP_PASSWORD_HASH` | empty | Password hash. Empty means this computer only |
| `DB_PATH` | `data/tracker.db` | The database file |
| `PLAN_PATH` | `data/plan.json` | The training plan file |
| `RUN_HISTORY_START` | `2026-01-01` | How far back Garmin and Google sync go |
| `GARMIN_API_KEY` | empty | Garmin sync |
| `STRAVA_CLIENT_ID`, `STRAVA_CLIENT_SECRET` | empty | Strava sync |
| `STRAVA_REDIRECT_URI` | `http://localhost:8000/running/callback` | Where Strava sends you back |
| `STRAVA_API_BASE`, `STRAVA_OAUTH_BASE` | Strava's addresses | Only if Strava moves its API |
| `RAW_RETENTION_DAYS` | `7` | Days to keep raw Strava data |
| `STRAVA_WEBHOOK_ENABLED`, `WEBHOOK_VERIFY_TOKEN` | off | Strava push updates. Needs a public HTTPS address |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | empty | Fitbit sync |
| `GOOGLE_REDIRECT_URI` | `https://www.google.com` | Where Google sends you back |
| `LLM_URL` | empty | Address of Ollama. Empty hides the Ask box |
| `LLM_MODEL` | `qwen3.5:9b` | Which model to use |
| `LLM_PRELOAD`, `LLM_KEEP_ALIVE` | off, `15m` | Load the model early, and how long to keep it |

## Make the plan yours

`data/plan.json` is an example written for this project: 12 weeks to a half marathon,
with round paces. It isn't coaching advice. Copy it so updates never overwrite yours:

```bash
cp data/plan.json data/my-plan.json      # then set PLAN_PATH=data/my-plan.json in .env
```

- `start` is a Monday. Weeks count down, so the highest `n` comes first and week 1 is
  race week.
- `race_date`, and the `date` in the race session, are your race day.
- `paces` are seconds per km. `E` is easy, `M` marathon or steady, `T` threshold,
  `TENK` 10k pace, `I` intervals and `R` short reps.
- `text` is what you read, like `2E + 4 × 1 km T, 1 min rest + 2E`. `parts` is what the
  app checks, like `{"zone": "T", "reps": 4, "km": 1}`. Keep the two in step.
- `goals` is optional and puts marks on the marathon prediction, like
  `"goals": [{"label": "Goal 4:00", "minutes": 240}]`.

You can also change a single session on the Week page. Those edits are saved in your
database, not in the plan file.

## What's inside

- The Calendar shows every run and activity, with splits, sections and heart rate.
- The Week page compares one week with the plan. A session counts as done at 85% of the
  planned volume and close to the planned pace.
- The Progress page shows weekly distance, a fitness trend, best efforts and a rough
  marathon prediction.
- The Lab lets you pick any two things and see how they relate.
- The Health page connects Google and lists recent nights.

At the top of the Lab, five fixed questions get an answer that holds other causes
steady. The bar is a 95% range. If it crosses "no effect", the data can't tell yet.

![Five cards, each with a question, an estimated effect and its 95% range](docs/images/lab-insights.png)

The demo script plants known effects, so you can check the maths. Every 5 °C costs
8 s/km, and an hour less sleep costs 7 s/km. The cards in the picture found 8.1 and 7.6.
With the example plan and `--today 2026-12-24` on the seed command, you get 8.3 and 7.7.
The plan matters a little because it decides which runs count as easy. A link still isn't proof of cause. The note about a hot summer on the heat
card is a fixed text, so ignore it if it doesn't fit your year.

## Ask in plain English (optional)

With a language model on your own computer, you can type a question and the Lab picks
the chart.

![A question typed into the Ask box while the button says Thinking](docs/images/lab-ask-question.png)

![The answer: resting heart rate against sleep, with a downward trend line](docs/images/lab-ask-answer.png)

1. Install [Ollama](https://ollama.com) and run `ollama pull qwen3.5:4b`. This is a
   download of several GB. The default, `qwen3.5:9b`, needs about 8 GB of free memory.
2. In `.env`, set `LLM_URL=http://127.0.0.1:11434` and `LLM_MODEL=qwen3.5:4b`.
3. Restart. The Ask box appears in the Lab.

The model gets your question and the list of things you can plot. It never gets your
runs or nights. The chart is worked out in your browser.

The pictures show a real answer from the 4B model on made-up data. Small models also
get it wrong. In a test of 36 questions during development, the 4B model picked the right
chart for 30 and the 9B model for 32. That test isn't part of this repo, so treat the
numbers as a rough guide. Read the line under the box before you trust a chart.

Everything else works without a model.

## Run it in Docker (optional)

There is no ready-made image to download. You build it from this folder. The pictures in
`docs/images` are only for this page and aren't part of the image.

### Set a password

Docker needs a password, because the app only skips the login for direct visits from
the same computer. Pick a long one and make a hash of it:

```bash
docker build -t runtracker .
docker run --rm -it runtracker python -c 'from argon2 import PasswordHasher; from getpass import getpass; print(PasswordHasher().hash(getpass("Password: ")))'
```

Paste the whole output, starting with `$argon2id$`, into `.env` after
`APP_PASSWORD_HASH=`. Don't add quotes. Keep the password itself in a password manager.

### Start it

```bash
docker run -d --name runtracker --restart unless-stopped \
  --cap-drop=ALL --security-opt no-new-privileges \
  -p 127.0.0.1:8000:8000 -v runtracker-data:/data --env-file .env runtracker
```

Open <http://localhost:8000> and log in with any username and your password.

Your database is in the `runtracker-data` volume, so it survives when you replace the
container. `docker volume rm` or `docker system prune --volumes` can delete it. To make a
backup, stop the container and copy the file out:

```bash
docker stop runtracker && docker cp runtracker:/data/tracker.db ./data/backup.db && docker start runtracker
```

- Leave `DB_PATH` out of `.env` here, or your data won't land in the volume.
- For your own plan, set `PLAN_PATH=/data/my-plan.json` in `.env` before you start the
  container, and add `-v "$PWD/data/my-plan.json:/data/my-plan.json:ro"` to `docker run`.
- For Ollama on the same Mac or Windows computer, set
  `LLM_URL=http://host.docker.internal:11434`.

### Open it from your phone

Keep `127.0.0.1` in the command above. It keeps the app off your network. Put something
in front of it that adds HTTPS, such as a private Tailscale address or your own reverse
proxy, because the password is sent with every request. Always set a password first.

## What leaves your computer

- Garmin, Strava and Google get requests for your own data, if you connect them.
- Open-Meteo gets the start point of new Garmin runs, rounded to about 1 km, and the
  dates, to look up the weather. The location isn't stored.
- Ollama gets your question, on the address you set. Use one you control.

There is no analytics and no account with this project.

## Update

Your `.env`, `data/tracker.db` and `data/my-plan.json` aren't part of the repo, so
updating leaves them alone. Back up `data/tracker.db` first anyway, with the app stopped.

```bash
git pull
source .venv/bin/activate && pip install -r requirements.txt
```

Then start the app again. If you downloaded a ZIP, unzip the new one into a new folder
and copy those three files across. With Docker, run `docker build` again, then
`docker rm -f runtracker`, then the same `docker run` command.

If you want to change the code privately, keep your copy in a private repo and add this
one as a second remote. GitHub forks of a public repo are public, so don't use a fork
for private changes.

```bash
git remote rename origin upstream
git remote add origin YOUR-PRIVATE-REPO-URL
git pull upstream main                   # later, to get updates
```

Run `git status` before every commit. If `.env` or anything in `data/` other than
`plan.json` shows up, stop.

## Tests

```bash
python -m pytest -q
```

The tests use made-up data, their own plan and a temporary database. They don't read
your keys or call any service. One test needs Node.js and is skipped without it.
`scripts/smoke.sh` checks a running copy that has a password.

```
app/core/            settings, database, login
app/modules/         one folder per area: running, health, lab, autosync
data/plan.json       the example plan
docs/                demo data script and pictures
tests/               unit, contract and security checks
```

## License

RunTracker is released under the MIT License. You can use, change and share it, as long as
you keep the copyright and license notice. See [LICENSE](LICENSE).
