import groovy.json.JsonSlurper
import java.util.Properties

plugins {
    id("com.android.application")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

// Name and store identifier come from packages/brand/brand.json (brand in one place).
// Until the owner confirms the final name, app_identifiers.android is empty and the build
// uses a placeholder that Google Play refuses, so an interim build cannot be published.
@Suppress("UNCHECKED_CAST")
val brand = JsonSlurper().parse(rootProject.file("../../../packages/brand/brand.json")) as Map<String, Any?>
val brandAndroidId = (brand["app_identifiers"] as Map<String, Any?>)["android"] as String?
val brandLabel = (brand["short_name"] ?: brand["product_name"]) as String

// Release signing is supplied outside the repository (android/key.properties, never committed).
val keyPropertiesFile = rootProject.file("key.properties")
val keyProperties = Properties().apply {
    if (keyPropertiesFile.exists()) keyPropertiesFile.inputStream().use { load(it) }
}

android {
    namespace = "com.example.aadhi_mobile"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        buildConfig = true
    }

    defaultConfig {
        applicationId = brandAndroidId ?: "com.example.aadhi_mobile"
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName
        manifestPlaceholders["appLabel"] = brandLabel
        manifestPlaceholders["usesCleartextTraffic"] = "false"
    }

    signingConfigs {
        if (keyPropertiesFile.exists()) {
            create("release") {
                keyAlias = keyProperties.getProperty("keyAlias")
                keyPassword = keyProperties.getProperty("keyPassword")
                storeFile = file(keyProperties.getProperty("storeFile"))
                storePassword = keyProperties.getProperty("storePassword")
            }
        }
    }

    buildTypes {
        debug {
            // A local backend is plain HTTP (http://10.0.2.2:8080). Release stays HTTPS only.
            manifestPlaceholders["usesCleartextTraffic"] = "true"
        }
        release {
            // Unsigned unless a key is supplied; a store build needs the owner's upload key.
            signingConfig = signingConfigs.findByName("release")
        }
    }
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

flutter {
    source = "../.."
}
