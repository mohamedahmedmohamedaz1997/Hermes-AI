plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

import java.net.URI

// Build-time secrets: read at BUILD time only, never printed/logged.
// tunnel_url.txt -> BuildConfig.BRIDGE_URL ; bridge/token.txt -> BuildConfig.BRIDGE_TOKEN
val tunnelFile = rootProject.file("../pointer/tunnel.json")
val tokenFile = rootProject.file("../server/bridge/token.txt")
if (!tunnelFile.exists()) throw GradleException("Missing tunnel_url.txt — tunnel worker has not written it yet")
if (!tokenFile.exists()) throw GradleException("Missing bridge/token.txt")
val bridgeUrl = tunnelFile.readText(Charsets.UTF_8).trim().trimEnd('/')
val bridgeToken = tokenFile.readText(Charsets.UTF_8).trim()
if (!bridgeUrl.startsWith("https://")) throw GradleException("BRIDGE_URL must be https")
if (bridgeToken.isEmpty()) throw GradleException("Empty bridge token")
val bridgeHost = URI(bridgeUrl).host ?: throw GradleException("Cannot parse host from BRIDGE_URL")

// v1.3.3 — release signing (NOT debug). The release keystore is NOT in
// this repo and must never be invented here: it is read from
// keystore.properties at the project root (storeFile, storePassword,
// keyAlias, keyPassword), which the user supplies. No release keystore
// exists yet (only debug.keystore), so a release build CANNOT be signed
// until the user provides one — the build fails loudly instead of
// silently falling back to the debug keystore. The manual build
// (build_manual.py) is unaffected: it signs with the debug keystore,
// exactly like v1.3.1/v1.3.2.
val keystorePropertiesFile = rootProject.file("keystore.properties")
val keystoreProperties = java.util.Properties()
if (keystorePropertiesFile.exists()) {
    keystoreProperties.load(java.io.FileInputStream(keystorePropertiesFile))
}

android {
    namespace = "com.musehermes.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.musehermes.app"
        minSdk = 26
        targetSdk = 34
        versionCode = 3
        versionName = "1.0.2"
        ndk {
            abiFilters += "arm64-v8a"
        }
        buildConfigField("String", "BRIDGE_URL", "\"$bridgeUrl\"")
        buildConfigField("String", "BRIDGE_HOST", "\"$bridgeHost\"")
        buildConfigField("String", "BRIDGE_TOKEN", "\"$bridgeToken\"")
    }

    signingConfigs {
        // Release signing from keystore.properties (user-supplied). If
        // the file is absent the config is left unconfigured on purpose:
        // the release build then fails at packaging instead of shipping
        // a debug-signed "release". See the note at the top of this file.
        if (keystorePropertiesFile.exists()) {
            create("release") {
                keyAlias = keystoreProperties["keyAlias"] as String
                keyPassword = keystoreProperties["keyPassword"] as String
                storeFile = file(keystoreProperties["storeFile"] as String)
                storePassword = keystoreProperties["storePassword"] as String
            }
        }
    }

    buildTypes {
        release {
            // v1.3.3: R8 minification + resource shrinking for release.
            // proguard-rules.pro keeps the @JavascriptInterface bridges,
            // MainActivity and the background receiver — R8 must never
            // strip or rename them (JS calls them by name).
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
            signingConfig = signingConfigs.findByName("release")
        }
        debug {
            // debug signing (default debug keystore) — sideloadable
        }
    }

    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }

    splits {
        abi {
            isEnable = true
            reset()
            include("arm64-v8a")
            isUniversalApk = false
        }
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.swiperefreshlayout:swiperefreshlayout:1.1.0")
    implementation("androidx.core:core-splashscreen:1.0.1")
    implementation("com.google.android.material:material:1.12.0")
    // v1.3.9: biometric lock (fingerprint/face) for the Gateway Token.
    implementation("androidx.biometric:biometric:1.1.0")
}
