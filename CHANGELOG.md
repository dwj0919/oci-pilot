# Changelog

All notable changes to oci-pilot are documented here, organised by date.
There are no versioned releases yet; entries follow the git history as-is.

## 2026-11-09

- Scrubbed a deployment-specific path from a comment in `rotate-logs.sh`
  (replaced a hard-coded server path with a placeholder).
- Server ops toolbox: added a set-hostname action.

## 2026-11-08

- Added a browser graphical console (VNC in a popup window).
- Console page now surfaces API errors in the page instead of failing silently.
- Serial console: auto-heal connection `409` by deleting stale connections
  and retrying.
- VNC tunnel: wait for the console connection to become `ACTIVE` before
  tunneling; labelled the hops.
- VNC inner hop: accept legacy `ssh-rsa` host keys via a bare Paramiko
  transport.
- VNC tunnel: switched from Paramiko to the system OpenSSH subprocess.
- Serial console command: added `-i` to `ProxyCommand`, allow `ssh-rsa` on
  both hops.
- Added a serial console tutorial: GRUB menu editing and manual boot from
  the `grub>` prompt.
- Server ops toolbox: fail2ban, key-only login, verified SSH port change,
  swap, BBR, timezone, system update.
- Fixed ops templates: `sudo` swapon/sysctl reads, ensure `/run/sshd`
  exists before restarting sshd.
- Added an English summary to the README.
- Added `.dockerignore` for leaner Docker builds.
- Added GitHub Actions CI running the test suites.
- Removed the email and domain features to focus on OCI management.

## 2026-10-18

- Initial open-source release (MIT).
- Added `docker-compose.yml` and compose docs.
- Marked the Telegram token and allowed IDs as required (the only login
  method).
- Added an R-Bot relationship statement (learning reimplementation, not a
  crack).
