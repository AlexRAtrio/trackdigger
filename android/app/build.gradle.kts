plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("org.jetbrains.kotlin.plugin.serialization")
}

android {
    namespace = "app.trackdigger.player"
    compileSdk = 36

    defaultConfig {
        applicationId = "app.trackdigger.player"
        minSdk = 31
        targetSdk = 36
        versionCode = 11
        versionName = "0.3.7"
    }

    // Releases are signed with a fixed key so a new APK installs over the old one. The key
    // lives in GitHub secrets (see docs/android-signing.md): CI writes it to a file and sets
    // TRACKDIGGER_KEYSTORE / TRACKDIGGER_KEYSTORE_PASSWORD. Without them (local builds) the
    // APK is signed with the normal Android debug key.
    val keystorePath = System.getenv("TRACKDIGGER_KEYSTORE")
    val keystorePassword = System.getenv("TRACKDIGGER_KEYSTORE_PASSWORD")
    val hasSigningKey = !keystorePath.isNullOrBlank() && !keystorePassword.isNullOrBlank()
    signingConfigs {
        if (hasSigningKey) {
            create("sideload") {
                storeFile = file(keystorePath!!)
                storePassword = keystorePassword
                keyAlias = "trackdigger"
                keyPassword = keystorePassword
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            if (hasSigningKey) signingConfig = signingConfigs.getByName("sideload")
        }
        debug {
            if (hasSigningKey) signingConfig = signingConfigs.getByName("sideload")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    testOptions { unitTests.isIncludeAndroidResources = true }
}

kotlin {
    jvmToolchain(17)
}

dependencies {
    val media3 = "1.8.0"
    implementation(platform("androidx.compose:compose-bom:2025.08.00"))
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("androidx.activity:activity-compose:1.10.1")
    implementation("androidx.core:core-ktx:1.16.0")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.9.2")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.9.2")
    implementation("androidx.media3:media3-exoplayer:$media3")
    implementation("androidx.media3:media3-session:$media3")
    implementation("androidx.documentfile:documentfile:1.1.0")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.9.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-guava:1.10.2")

    testImplementation(platform("androidx.compose:compose-bom:2025.08.00"))
    testImplementation("androidx.compose.ui:ui-test-junit4")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.robolectric:robolectric:4.15.1")
    testImplementation("androidx.media3:media3-test-utils:$media3")
    testImplementation("androidx.media3:media3-test-utils-robolectric:$media3")
    debugImplementation("androidx.compose.ui:ui-test-manifest")
}
