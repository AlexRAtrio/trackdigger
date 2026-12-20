# Android signing key

Android only installs an update over an app if both APKs are signed with the same key. The
key is not in the repository. GitHub Actions reads it from two repository secrets:

- `ANDROID_KEYSTORE_BASE64`: the keystore file, base64-encoded (one long line).
- `ANDROID_KEYSTORE_PASSWORD`: its password (also the key password). The key alias is `trackdigger`.

Add them under Settings, Secrets and variables, Actions, New repository secret. The Android
workflow stops with a clear error if the first one is missing.

Local builds without those variables are signed with the Android debug key, so they will not
install over a release APK (uninstall first).

To make a new key (this breaks updates over existing installs):
`keytool -genkeypair -v -keystore trackdigger.p12 -storetype PKCS12 -alias trackdigger -keyalg RSA -keysize 4096 -validity 36500`,
then `base64 -w0 trackdigger.p12` for the secret.
