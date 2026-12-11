# Tribox Updater

The Tritium checks this GitHub repository about two minutes after Ubuntu boots and one hour after each run. It compares the published stable release with the installed Tribox package, downloads a newer release, verifies GitHub’s SHA-256 digest and the package metadata, and applies it with APT. The launcher reloads when Home is idle. The update job runs in the background and respects an APT hold.

## Install on the Tritium

Install 0.4.0 or later once to enable the updater. Run these commands from the directory containing the downloaded package.

```sh
sudo apt install ./Tribox_TV_Update_0.4.0.deb
sudo reboot
```

For a private repository, use a fine-grained GitHub token restricted to `crispenkellyinventions/tribox-updater` with **Contents: Read-only**. Run `sudo tribox-update --set-token` on the Tritium and enter the token at the hidden prompt. The updater sends it only to `api.github.com`. Public release repositories work without a token.

```sh
sudo tribox-update --check
sudo systemctl start tribox-update.service
sudo journalctl -u tribox-update.service -n 30 --no-pager
```

Use `sudo systemctl disable --now tribox-update.timer` to pause the checks and `sudo systemctl enable --now tribox-update.timer` to resume them. Use the recovery steps in the [package readme](package-root/usr/share/doc/tribox-tv-update/README) if the launcher fails to start.

## Publish the next numbered update

1. Update the package sources. Bump `Version` in `package-root/DEBIAN/control` and match it in `package-root/usr/lib/tribox-tv/version.txt`. Use a new number for each release, for example 0.4.1, 0.4.2, then 0.5.0.
2. Run `python3 -m unittest discover -s tests`. Commit and push the changes. Run `./tools/build-release ./dist` to build the Debian package from that commit on a Debian or Ubuntu machine.
3. Publish a GitHub **Release** for the matching tag, such as `v0.4.1`, with `Tribox_TV_Update_0.4.1.deb` attached. Publish it as the latest stable release when it’s ready for the box. GitHub’s asset API supplies the SHA-256 digest automatically.

For example, after pushing the 0.4.1 commit, use the authenticated GitHub CLI with the correct repository as the remote.

```sh
git tag v0.4.1
git push origin v0.4.1
gh release create v0.4.1 ./dist/Tribox_TV_Update_0.4.1.deb --verify-tag --latest --title "Tribox 0.4.1" --notes "Describe the changes in this release."
```

A GitHub Release is the deployment step. Test it on the Tritium or publish it as a prerelease until it is ready. Give write access to the updater repository only to people authorized to release Tribox updates.

When a transfer fails or its digest differs, the timer checks again at the next interval. If APT unpacked a verified Tribox package before its configuration was interrupted, the updater tries to finish configuring that package on the next run. Release and installation details are recorded in the system journal.

The [updater](package-root/usr/lib/tribox-tv/updater.py), [systemd timer](package-root/usr/lib/systemd/system/tribox-update.timer), and the source used to build each full Tribox release live in this repository. The [Trit Store catalog](catalog.json) uses its own repository configuration.
