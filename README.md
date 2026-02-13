# PCO Timer for ProPresenter

Automatically display **live countdown timers** from Planning Center Online on your ProPresenter stage display.

When your worship leader or tech team clicks through items in a live PCO plan, the countdown timer on your stage screen updates in real time — no manual input needed.

## How It Works

```
Planning Center Online  ──>  This Script  ──>  ProPresenter Stage Display
   (live service)          (runs quietly       (countdown timer)
                            in background)
```

- Automatically detects which plan is currently live — no need to tell it which one
- When a service is live in PCO, the timer counts down the current item
- When the operator advances to the next item, the timer resets automatically
- When an item runs over, the timer goes negative
- When no service is live, the timer stops

The script runs silently in the background — no window, no interaction needed.

---

## What You Need

- **Python 3.10+** installed on the same computer running ProPresenter
- A **Planning Center Online** account with API access
- **ProPresenter 7** with the network API enabled (port 1025)

## Quick Start

### Step 1: Install Python

- **macOS:** `brew install python` or download from [python.org](https://www.python.org/downloads/)
- **Windows:** Download from [python.org](https://www.python.org/downloads/) — check **"Add Python to PATH"** during installation

### Step 2: Install dependencies

Open Terminal (macOS) or Command Prompt (Windows) and run:

```bash
pip install requests python-dotenv
```

### Step 3: Get your PCO API credentials

1. Go to [api.planningcenteronline.com](https://api.planningcenteronline.com/)
2. Sign in with your Planning Center account
3. Click **"Personal Access Tokens"** in the top navigation
4. Click **"Create a new token"** — give it a name like "ProPresenter Timer"
5. Copy the **Application ID** and **Secret**

> **Important:** The secret is only shown once. If you lose it, you'll need to create a new token.

### Step 4: Find your Folder ID or Service Type ID

The script needs to know which service types to monitor. Pick one of these options:

**Option A: Folder ID** — monitors *all* service types inside a PCO folder.

Go to this URL in your browser and find the folder that contains your service types. Copy its `id` number.

```
https://api.planningcenteronline.com/services/v2/folders
```

**Option B: Service Type ID** — monitors a *single* service type.

Go to this URL and find the service type you want. Copy its `id` number. This is useful if your service types aren't in a folder, or you only need one.

```
https://api.planningcenteronline.com/services/v2/service_types
```

### Step 5: Configure

1. Download `pco_timer_for_pro7.pyw` and `.env.example` into a folder on your computer
2. Rename `.env.example` to `.env`
3. Open `.env` in a text editor and fill in your values:

```ini
PCO_APP_ID=your_app_id_here
PCO_SECRET=your_secret_here

# Use ONE of the following:

# Option A: Monitor all service types in a folder
PCO_FOLDER_ID=your_folder_id

# Option B: Monitor a specific service type
# PCO_SERVICE_TYPE_ID=your_service_type_id
```

If both are set, `PCO_SERVICE_TYPE_ID` takes priority.

### Step 6: Set up ProPresenter

1. Make sure ProPresenter's network API is enabled (check **Preferences > Network** — port 1025)
2. Go to **Screens > Configure Screens**
3. Select your Stage Display screen and click **Edit Layout**
4. Add a new **"Timer"** element
5. Select the timer named **"PCO Timer"** (the script creates it automatically on first run)
6. Adjust font, size, and position as you like

> **Tip:** The timer name defaults to "PCO Timer" and can be changed via `PRO7_TIMER_NAME` in your `.env` file.

### Step 7: Test it

```bash
cd /path/to/your-folder
python pco_timer_for_pro7.pyw
```

You should see status messages in the terminal. If a service is live in PCO, the ProPresenter timer will start counting down.

Press `Ctrl+C` to stop.

---

## Running Automatically on Startup

Once everything works, you'll want the script to start automatically when the computer boots — no need to open a terminal every time.

### macOS (launchd)

1. Create the file `~/Library/LaunchAgents/com.pco-timer.plist` with this content:

   ```xml
   <?xml version="1.0" encoding="UTF-8"?>
   <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
   <plist version="1.0">
   <dict>
       <key>Label</key>
       <string>com.pco-timer</string>
       <key>ProgramArguments</key>
       <array>
           <string>/usr/bin/python3</string>
           <string>/path/to/your-folder/pco_timer_for_pro7.pyw</string>
       </array>
       <key>RunAtLoad</key>
       <true/>
       <key>KeepAlive</key>
       <true/>
       <key>StandardOutPath</key>
       <string>/tmp/pco-timer.stdout.log</string>
       <key>StandardErrorPath</key>
       <string>/tmp/pco-timer.stderr.log</string>
   </dict>
   </plist>
   ```

2. Update the path to where you placed the script

3. Start it:
   ```bash
   launchctl load ~/Library/LaunchAgents/com.pco-timer.plist
   ```

4. To stop it:
   ```bash
   launchctl unload ~/Library/LaunchAgents/com.pco-timer.plist
   ```

### Windows (Task Scheduler)

1. Press `Win + R`, type `taskschd.msc`, press Enter
2. Click **"Create Basic Task..."**
3. Name: `PCO Timer for ProPresenter`
4. Trigger: **"When I log on"**
5. Action: **"Start a program"**
   - Program/script: `pythonw.exe`
   - Arguments: `"C:\Users\YOUR_USERNAME\path\to\pco_timer_for_pro7.pyw"`
6. Check **"Open the Properties dialog..."** before clicking Finish
7. In Properties:
   - Conditions tab: Uncheck **"Start the task only if the computer is on AC power"**
   - Settings tab: Uncheck **"Stop the task if it runs longer than..."**
   - Settings tab: Check **"If the task fails, restart every..."** and set to 1 minute

To test: right-click the task and select **"Run"**, then check that the timer appears in ProPresenter.

---

## Stopping the Script

| How you started it | How to stop it |
|---|---|
| From a terminal | `Ctrl+C` |
| macOS launchd | `launchctl unload ~/Library/LaunchAgents/com.pco-timer.plist` |
| macOS (force) | `pkill -f pco_timer_for_pro7.pyw` |
| Windows Task Scheduler | Right-click the task and select **"End"** |
| Windows (force) | Open Task Manager, find `pythonw.exe`, and click **End task** |

---

## Troubleshooting

| Problem | What to do |
|---|---|
| Script won't start | Make sure Python is installed: run `python3 --version`. Then install dependencies: `pip install requests python-dotenv` |
| "PCO_APP_ID and PCO_SECRET are required" | Create a `.env` file with your credentials (copy from `.env.example`) |
| "PCO authentication failed (401)" | Double-check your Application ID and Secret are correct |
| "No live service found" but one is running | Verify your Folder ID or Service Type ID is correct. Make sure the plan is actually in **Live** mode in PCO (not just scheduled). |
| Timer not showing in ProPresenter | Check that ProPresenter's network API is enabled (port 1025). Add a Timer element to your stage display and select "PCO Timer". |
| ProPresenter unreachable | Make sure ProPresenter is running on the same computer (or set `PRO7_HOST` in `.env` for a remote machine). Check that port 1025 is correct. |
| Log file getting large | The log auto-rotates at 1 MB and keeps 3 backups. You can safely delete old `.log.1`, `.log.2` files. |

---

## File Overview

You only need two files to run:

| File | Purpose |
|---|---|
| `pco_timer_for_pro7.pyw` | The script (runs in the background, no window) |
| `.env` | Your credentials and settings (never share this file) |

The script automatically creates `pco_timer.log` for troubleshooting.

---

## Security

- Your credentials are stored only in `.env` — keep this file private and never commit it to git
- The PCO token is read-only (it can only view Services data, not change anything)
- You can revoke the token anytime at [api.planningcenteronline.com](https://api.planningcenteronline.com/)

---

## Optional Settings

These can be added to your `.env` file if needed (defaults work for most setups):

| Setting | Default | Description |
|---|---|---|
| `PRO7_HOST` | `localhost` | ProPresenter computer address |
| `PRO7_PORT` | `1025` | ProPresenter API port |
| `PRO7_TIMER_NAME` | `PCO Timer` | Name of the timer in ProPresenter |
