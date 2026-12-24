package com.ana.assistant

import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import java.util.Locale

data class InstalledApp(
    val label: String,
    val normalizedLabel: String,
    val packageName: String
)

/**
 * Safely discovers and launches launcher-enabled apps installed on the device.
 */
class InstalledAppResolver(private val context: Context) {
    @Volatile
    private var cachedApps: List<InstalledApp> = emptyList()

    fun refreshCache(): List<InstalledApp> {
        val pm = context.packageManager
        val mainIntent = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val resolved = try {
            pm.queryIntentActivities(mainIntent, PackageManager.MATCH_ALL)
        } catch (_: Exception) {
            pm.queryIntentActivities(mainIntent, 0)
        }
        val list = resolved.mapNotNull { info ->
            val pkg = info.activityInfo?.packageName ?: return@mapNotNull null
            val rawLabel = info.loadLabel(pm)?.toString()?.trim().orEmpty()
            if (rawLabel.isBlank()) return@mapNotNull null
            InstalledApp(
                label = rawLabel,
                normalizedLabel = normalizeName(rawLabel),
                packageName = pkg
            )
        }.distinctBy { it.packageName }
        cachedApps = list
        return list
    }

    fun findBestMatch(queryRaw: String): InstalledApp? {
        val apps = cachedApps.ifEmpty { refreshCache() }
        val q = normalizeName(queryRaw)
        if (q.isBlank()) return null

        // Exact match
        apps.firstOrNull { it.normalizedLabel == q }?.let { return it }

        // Starts-with or contains match
        apps.firstOrNull { it.normalizedLabel.startsWith(q) }?.let { return it }
        apps.firstOrNull { q in it.normalizedLabel || it.normalizedLabel in q }?.let { return it }

        // Token overlap
        val qTokens = q.split(" ").filter { it.isNotBlank() }.toSet()
        if (qTokens.isEmpty()) return null
        var best: InstalledApp? = null
        var bestScore = 0.0
        for (app in apps) {
            val aTokens = app.normalizedLabel.split(" ").filter { it.isNotBlank() }.toSet()
            if (aTokens.isEmpty()) continue
            val inter = qTokens.intersect(aTokens).size.toDouble()
            val union = qTokens.union(aTokens).size.toDouble()
            val jaccard = inter / union
            if (jaccard > bestScore) {
                bestScore = jaccard
                best = app
            }
        }
        return if (bestScore >= 0.45) best else null
    }

    fun launch(app: InstalledApp): Boolean {
        val launchIntent = context.packageManager.getLaunchIntentForPackage(app.packageName) ?: return false
        launchIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        return try {
            context.startActivity(launchIntent)
            true
        } catch (_: Exception) {
            false
        }
    }

    private fun normalizeName(input: String): String =
        input.lowercase(Locale.getDefault())
            .replace("whats app", "whatsapp")
            .replace("you tube", "youtube")
            .replace("g mail", "gmail")
            .replace(Regex("[^a-z0-9\\s]"), " ")
            .replace(Regex("\\s+"), " ")
            .trim()
}
