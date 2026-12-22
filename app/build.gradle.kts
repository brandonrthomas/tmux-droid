import java.io.File
import java.util.Properties

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
}

android {
    namespace = "dev.tmuxdroid"
    compileSdk = 37

    defaultConfig {
        // -PtdroidAppId=… builds under another id (to update an install made under an older id)
        applicationId = (project.findProperty("tdroidAppId") as String?) ?: "dev.tmuxdroid"
        minSdk = 31
        targetSdk = 36
        versionCode = 4
        versionName = "0.4.0-beta.1"
    }

    // The release key stays out of the repo: a properties file (storeFile, storePassword, keyAlias,
    // keyPassword) at $TDROID_SIGNING, else ~/.config/tmux-droid/signing.properties. Without it the
    // release APK is built unsigned.
    val signing = File(System.getenv("TDROID_SIGNING")
        ?: "${System.getProperty("user.home")}/.config/tmux-droid/signing.properties")
    val releaseSigning = if (signing.isFile) signingConfigs.create("release") {
        val p = Properties().apply { signing.inputStream().use { load(it) } }
        fun prop(k: String): String = p.getProperty(k) ?: throw GradleException("$signing has no $k")
        storeFile = file(prop("storeFile"))
        storePassword = prop("storePassword")
        keyAlias = prop("keyAlias")
        keyPassword = prop("keyPassword")
    } else null

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = releaseSigning
        }
    }

    buildFeatures {
        compose = true
    }

    packaging {
        resources {
            excludes += setOf("META-INF/versions/9/OSGI-INF/MANIFEST.MF", "META-INF/DEPENDENCIES", "META-INF/LICENSE*", "META-INF/NOTICE*")
        }
    }
}

dependencies {
    implementation(platform(libs.compose.bom))
    implementation(libs.compose.material3)
    implementation(libs.compose.material.icons)
    implementation(libs.compose.ui)
    implementation(libs.compose.ui.tooling.preview)
    debugImplementation(libs.compose.ui.tooling)
    implementation(libs.activity.compose)
    implementation(libs.lifecycle.runtime.compose)
    implementation(libs.navigation.compose)
    implementation(libs.serialization.json)
    implementation(libs.sshj)
    implementation(libs.bcprov)
    implementation(libs.markdown.m3)
    implementation(libs.biometric)
    implementation(libs.fragment)
    testImplementation(libs.junit)
    testImplementation(libs.kotlin.test)
}
