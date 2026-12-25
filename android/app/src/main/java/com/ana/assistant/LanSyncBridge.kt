package com.ana.assistant

import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.PrintWriter
import java.net.InetSocketAddress
import java.net.Socket

/**
 * Optional local-network (LAN) companion bridge for sending allow-listed commands
 * or status pings between Ana Android and Ana Windows without any cloud server.
 */
object LanSyncBridge {
    fun sendCommandToPeer(
        host: String,
        port: Int,
        token: String,
        commandText: String,
        messageType: String = "command",
        onResult: (ok: Boolean, reply: String) -> Unit
    ) {
        if (host.isBlank()) {
            onResult(false, "No Windows companion IP configured.")
            return
        }
        Thread {
            try {
                Socket().use { sock ->
                    sock.connect(InetSocketAddress(host, port), 2500)
                    sock.soTimeout = 4000
                    val writer = PrintWriter(sock.getOutputStream(), true)
                    val reader = BufferedReader(InputStreamReader(sock.getInputStream()))
                    val payload = JSONObject().apply {
                        put("token", token)
                        put("type", messageType)
                        put("text", commandText)
                    }
                    writer.println(payload.toString())
                    val line = reader.readLine()
                    if (line.isNullOrBlank()) {
                        onResult(false, "Empty response from PC companion.")
                    } else {
                        val resp = JSONObject(line)
                        onResult(resp.optBoolean("ok", false), resp.optString("reply", "Done"))
                    }
                }
            } catch (e: Exception) {
                onResult(false, "Could not reach PC companion: ${e.message ?: "connection error"}")
            }
        }.start()
    }

    fun sendDictationToPeer(
        host: String,
        port: Int,
        token: String,
        dictatedText: String,
        onResult: (ok: Boolean, reply: String) -> Unit
    ) {
        sendCommandToPeer(host, port, token, dictatedText, messageType = "dictate", onResult = onResult)
    }
}
