plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.universal.translator"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.universal.translator"
        minSdk = 26
        targetSdk = 34
        versionCode = 1
        versionName = "1.0.0"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    // Minimal AndroidX core for NotificationCompat & ContextCompat
    implementation("androidx.core:core-ktx:1.12.0")

    // Coroutines for non-blocking network & frame processing
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.7.3")

    // On-device ML Kit Text Recognition for Layer B visual OCR fallback
    implementation("com.google.mlkit:text-recognition:16.0.0")

    // Note: Networking and JSON serialization use built-in java.net.HttpURLConnection
    // and org.json.JSONObject/JSONArray to keep the companion APK lightweight.
}
