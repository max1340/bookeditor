package io.github.max1340.fb2repair

import android.app.Application
import io.github.max1340.fb2repair.data.LibraryModel
import io.github.max1340.fb2repair.data.Prefs
import io.github.max1340.fb2repair.data.Report
import io.github.max1340.fb2repair.data.Updater
import io.github.max1340.fb2repair.engine.Engine

class App : Application() {

    val prefs by lazy { Prefs(this) }

    /** Одна на процесс: обработка продолжается и без открытого экрана. */
    val library by lazy { LibraryModel(this, Engine(this), prefs) }

    val updater by lazy { Updater(this) }

    override fun onCreate() {
        super.onCreate()
        Report.watch(this)
        prefs  // тема нужна системе до первого экрана
        RepairService.createChannels(this)
    }
}
