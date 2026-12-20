# Android signing keys

Android only installs an update over an app if the new APK is signed by the same key, or by a
key the old one has handed over to (APK Signature Scheme v3 key rotation). No key is in the
repository. GitHub Actions reads them from four repository secrets:

- `ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`: the ORIGINAL key (alias `trackdigger`),
  base64-encoded, and its password (also the key password).
- `ANDROID_KEYSTORE_V2_BASE64`, `ANDROID_KEYSTORE_V2_PASSWORD`: the NEW key (alias `trackdigger`).

Add them under Settings, Secrets and variables, Actions, New repository secret.

The workflow builds an unsigned APK, then uses `apksigner rotate` to make the original key hand
over to the new one, with `--set-rollback false`: once a phone has installed a rotated APK, an
APK signed only with the original key can no longer update it. The APK is signed with both
(`--lineage`, `--rotation-min-sdk-version 28`), so phones with an older install update normally.

Why: the original key was once committed to the private repository with a weak password.

Local builds without the `TRACKDIGGER_KEYSTORE` / `TRACKDIGGER_KEYSTORE_PASSWORD` variables are
signed with the Android debug key, so they will not install over a release APK (uninstall first).
