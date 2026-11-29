# GitHub setup and Pi updates

## Create the repository
1. Create a new GitHub repository. Private is recommended because this is a family project.
2. Do not commit `.env`, the database, the Chromium profile, uploaded homework, or API keys.
3. From this project folder on your main computer:

```bash
git init
git branch -M main
git add .
git commit -m "Initial Lesson Gate app"
git remote add origin https://github.com/YOUR-USERNAME/lesson-gate-pi.git
git push -u origin main
```

## Install from GitHub on the Pi
For a public repository:

```bash
cd ~
git clone https://github.com/YOUR-USERNAME/lesson-gate-pi.git
cd lesson-gate-pi
chmod +x install_pi.sh update.sh check_update.sh
./install_pi.sh
```

For a private repository, configure a read-only GitHub deploy key on the Pi and clone with SSH:

```bash
ssh-keygen -t ed25519 -C "lesson-gate-pi" -f ~/.ssh/lesson_gate_deploy
cat ~/.ssh/lesson_gate_deploy.pub
```

Add that public key under the repository's Settings > Deploy keys without write access. Then add an SSH host entry:

```text
Host github-lesson-gate
  HostName github.com
  User git
  IdentityFile ~/.ssh/lesson_gate_deploy
  IdentitiesOnly yes
```

Clone with:

```bash
git clone git@github-lesson-gate:YOUR-USERNAME/lesson-gate-pi.git
```

## Update the Pi
Whenever new code is pushed to the `main` branch:

```bash
cd ~/lesson-gate-pi
./check_update.sh
./update.sh
```

`update.sh` backs up the SQLite database, performs a fast-forward-only pull, updates Python dependencies, and restarts the service. It preserves `.env`, `data/` (database, backups) and the Chromium profile because those are excluded from Git or live outside the repository.

## Recommended workflow
1. Edit and test on your main computer.
2. Commit and push to GitHub.
3. SSH into the Pi.
4. Run `./update.sh`.
5. Confirm the service status and test both child and parent screens.

Do not enable unattended automatic updates until releases are tested. A broken update could leave the child interface unusable.
