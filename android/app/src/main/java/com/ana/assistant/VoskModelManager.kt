package com.ana.assistant

import android.content.Context
import java.io.BufferedInputStream
import java.io.File
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.util.zip.ZipInputStream

/**
 * Manages offline Vosk English speech models in app-private storage.
 * Supports both the compact 40 MB model and the higher-accuracy 128 MB lgraph model.
 */
class VoskModelManager(context: Context) {
    private val modelsRoot = File(context.applicationContext.filesDir, "models")
    val smallModelDir = File(modelsRoot, MODEL_SMALL)
    val accurateModelDir = File(modelsRoot, MODEL_ACCURATE)

    val modelDir: File
        get() = if (isDirValid(accurateModelDir)) accurateModelDir else smallModelDir

    fun isAccurateModelReady(): Boolean = isDirValid(accurateModelDir)
    fun isSmallModelReady(): Boolean = isDirValid(smallModelDir)
    fun isModelReady(): Boolean = isDirValid(accurateModelDir) || isDirValid(smallModelDir)

    fun activeModelLabel(): String = when {
        isAccurateModelReady() -> "High-Accuracy Model ($MODEL_ACCURATE)"
        isSmallModelReady() -> "Fast Compact Model ($MODEL_SMALL)"
        else -> "Not installed"
    }

    private fun isDirValid(dir: File): Boolean {
        if (!dir.exists() || !dir.isDirectory) return false
        return File(dir, "conf/model.conf").exists() && File(dir, "am/final.mdl").exists()
    }

    fun downloadAndInstall(
        accurate: Boolean = false,
        onProgress: (percent: Int, message: String) -> Unit,
        onFinished: (success: Boolean, message: String) -> Unit
    ) {
        val targetName = if (accurate) MODEL_ACCURATE else MODEL_SMALL
        val targetUrl = if (accurate) URL_ACCURATE else URL_SMALL
        val targetDir = File(modelsRoot, targetName)

        Thread {
            val zipFile = File(modelsRoot, "$targetName.zip")
            try {
                if (!modelsRoot.exists()) modelsRoot.mkdirs()
                onProgress(0, "Connecting to model host…")

                val conn = (URL(targetUrl).openConnection() as HttpURLConnection).apply {
                    connectTimeout = 15000
                    readTimeout = 30000
                    instanceFollowRedirects = true
                }
                val totalBytes = conn.contentLengthLong
                conn.inputStream.use { input ->
                    FileOutputStream(zipFile).use { output ->
                        val buf = ByteArray(16384)
                        var downloaded = 0L
                        var lastPct = -1
                        while (true) {
                            val n = input.read(buf)
                            if (n <= 0) break
                            output.write(buf, 0, n)
                            downloaded += n
                            if (totalBytes > 0) {
                                val pct = ((downloaded * 75) / totalBytes).toInt().coerceIn(0, 75)
                                if (pct != lastPct) {
                                    lastPct = pct
                                    onProgress(pct, "Downloading offline model ($pct%)…")
                                }
                            }
                        }
                    }
                }

                onProgress(80, "Extracting offline model…")
                if (targetDir.exists()) targetDir.deleteRecursively()

                val canonicalRoot = modelsRoot.canonicalPath + File.separator
                ZipInputStream(BufferedInputStream(zipFile.inputStream())).use { zis ->
                    val buf = ByteArray(16384)
                    while (true) {
                        val entry = zis.nextEntry ?: break
                        val outFile = File(modelsRoot, entry.name)
                        if (!outFile.canonicalPath.startsWith(canonicalRoot)) {
                            throw SecurityException("Blocked unsafe zip path: ${entry.name}")
                        }
                        if (entry.isDirectory) {
                            outFile.mkdirs()
                        } else {
                            outFile.parentFile?.mkdirs()
                            FileOutputStream(outFile).use { fos ->
                                while (true) {
                                    val n = zis.read(buf)
                                    if (n <= 0) break
                                    fos.write(buf, 0, n)
                                }
                            }
                        }
                        zis.closeEntry()
                    }
                }
                zipFile.delete()

                if (isDirValid(targetDir)) {
                    AnaStateBus.update { it.copy(modelReady = true) }
                    onProgress(100, "Offline model ready")
                    onFinished(true, "Installed $targetName.")
                } else {
                    onFinished(false, "Downloaded archive did not contain expected Vosk files.")
                }
            } catch (e: Exception) {
                zipFile.delete()
                onFinished(false, "Model download failed: ${e.message ?: "network error"}")
            }
        }.start()
    }

    companion object {
        const val MODEL_SMALL = "vosk-model-small-en-us-0.15"
        const val MODEL_ACCURATE = "vosk-model-en-us-0.22-lgraph"
        const val URL_SMALL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
        const val URL_ACCURATE = "https://alphacephei.com/vosk/models/vosk-model-en-us-0.22-lgraph.zip"
    }
}
