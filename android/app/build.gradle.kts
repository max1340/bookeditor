import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
    id("com.chaquo.python")
}

// Номер версии меняем здесь. appVersion и abis можно передать при сборке: -PappVersion=0.1.1 -Pabis=arm64-v8a
val appVersion = providers.gradleProperty("appVersion").getOrElse("0.6.0")
val abis = providers.gradleProperty("abis").getOrElse("arm64-v8a,x86_64").split(",")  // x86_64 — для эмулятора

// Ключ подписи лежит вне репозитория, его создаёт android/tools/release.py --make-key.
val signingFolder = providers.environmentVariable("FB2REPAIR_SIGNING")
    .orElse(providers.systemProperty("user.home").map { "$it/fb2repair-signing" }).get()
val signingInfo = providers.fileContents(layout.projectDirectory.file("$signingFolder/keystore.properties"))
    .asText.map { text -> Properties().apply { load(text.reader()) } }.orNull

android {
    namespace = "io.github.max1340.fb2repair"
    compileSdk {
        version = release(37) { minorApiLevel = 1 }  // требует Compose 1.13
    }
    buildToolsVersion = "36.0.0"

    defaultConfig {
        applicationId = "io.github.max1340.fb2repair"
        minSdk = 29
        targetSdk = 36
        versionCode = appVersion.split(".").map(String::toInt).let { (major, minor, patch) -> major * 10000 + minor * 100 + patch }
        versionName = appVersion
        // Python 3.13 собирается только для 64 бит.
        ndk { abiFilters += abis }
    }

    signingConfigs {
        if (signingInfo != null) create("release") {
            storeFile = file("$signingFolder/${signingInfo.getProperty("storeFile")}")
            storePassword = signingInfo.getProperty("storePassword")
            keyAlias = signingInfo.getProperty("keyAlias")
            keyPassword = signingInfo.getProperty("keyPassword")
        }
    }

    buildTypes {
        // Стоит рядом с настоящим приложением: у него другой ключ подписи, и поверх его не поставить.
        debug {
            applicationIdSuffix = ".dev"
            resValue("string", "app_name", "FB2 Repair (dev)")
        }
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            signingConfig = signingConfigs.findByName("release")
        }
    }

    buildFeatures {
        compose = true
        resValues = true
    }

    // Язык приложения можно выбрать отдельно от языка телефона: Android 13 и новее показывает его в настройках.
    androidResources { generateLocaleConfig = true }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

// Движок общий с настольной версией: копируется при сборке, второй копии в репозитории нет.
val studio = rootDir.resolve("../studio_v2")
val engineDir = layout.buildDirectory.dir("engine")
val syncEngine = tasks.register<Sync>("syncEngine") {
    into(engineDir)
    from(studio.resolve("app")) {
        into("app")
        exclude("**/__pycache__/**")
    }
    // xsd.py ищет схемы сначала рядом с собой.
    from(studio.resolve("schemas")) { into("app/core/formats/schemas") }
}

chaquopy {
    defaultConfig {
        version = "3.13"
        pip {
            // Версии закреплены: бета собирается из того же, что проверяли.
            install("httpx==0.29.0")
            install("charset-normalizer==3.5.3")
            install("lxml==5.3.0")
            install("Pillow==11.0.0")
            install("pymorphy3==2.0.6")
            install("pymorphy3-dicts-ru==2.4.417150.4580142")
            install("pyspellchecker==0.9.1")
        }
        pyc { src = true }
        extractPackages("app.core.formats", "pymorphy3_dicts_ru", "spellchecker")
    }
    sourceSets {
        getByName("main") { srcDir(engineDir.get().asFile) }
    }
}

tasks.matching { it.name.startsWith("merge") && it.name.endsWith("PythonSources") }
    .configureEach { dependsOn(syncEngine) }

dependencies {
    implementation(platform("androidx.compose:compose-bom:2026.12.00"))
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.animation:animation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.activity:activity-compose:1.13.1")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.11.1")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.11.1")
    implementation("androidx.navigation:navigation-compose:2.10.2")
    implementation("androidx.core:core:1.20.0")

    testImplementation("junit:junit:4.13.2")
    // В android.jar для модульных тестов JSON — заглушка.
    testImplementation("org.json:json:20240303")
}
