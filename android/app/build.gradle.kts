plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
}

val syncJourneyAssets = tasks.register("syncJourneyAssets") {
    val repoRoot = rootProject.projectDir.parentFile
    val targetAssetsDir = file("src/main/assets")

    doLast {
        targetAssetsDir.mkdirs()
        listOf("data/india_cities.csv", "data/india_hubs.csv", "data/india_stations.csv", "data/corridor_counts.json").forEach { rel ->
            val src = File(repoRoot, rel)
            if (src.exists()) {
                src.copyTo(File(targetAssetsDir, src.name), overwrite = true)
            }
        }

        // Write ONLY non-secret client config into APK assets (never bundle upstream API keys)
        val allowedKeys = setOf(
            "BACKEND_URL",
            "APP_CLIENT_TOKEN",
            "GITHUB_REPO",
            "DEFAULT_ORIGIN_CITY",
            "DEFAULT_DESTINATION_CITY",
            "ORIGIN_RADIUS_KM",
            "DEST_RADIUS_KM",
            "MAX_RADIUS_KM",
            "MAX_HUBS_PER_MODE",
            "MAX_RAIL_PAIRS",
            "MAX_FLIGHT_PAIRS",
            "FIRST_MILE_RATE_PER_KM",
            "USE_MOCK_PROVIDERS"
        )
        val envFile = File(repoRoot, ".env")
        val filteredLines = if (envFile.exists()) {
            envFile.readLines().filter { line ->
                val trimmed = line.trim()
                val eq = trimmed.indexOf('=')
                eq > 0 && !trimmed.startsWith("#") && trimmed.substring(0, eq).trim() in allowedKeys
            }
        } else {
            emptyList()
        }
        File(targetAssetsDir, "env.txt").writeText(filteredLines.joinToString("\n") + "\n")
    }
}

android {
    namespace = "com.journeyoptimizer.app"
    compileSdk = 37
    buildToolsVersion = "36.0.0"

    defaultConfig {
        applicationId = "com.sukhad.yatra"
        minSdk = 26
        targetSdk = 36
        versionCode = 1
        versionName = "0.8.0"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        compose = true
    }

    testOptions {
        unitTests.isReturnDefaultValues = true
    }
}

tasks.matching { it.name == "preBuild" }.configureEach {
    dependsOn(syncJourneyAssets)
}

dependencies {
    implementation("androidx.core:core-ktx:1.16.0")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.9.4")
    implementation("androidx.activity:activity-compose:1.8.2")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")

    implementation(platform("androidx.compose:compose-bom:2026.02.01"))
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-graphics")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.material3:material3")

    testImplementation("junit:junit:4.13.2")
}
