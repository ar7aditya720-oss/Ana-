package com.ana.assistant

import java.util.concurrent.CopyOnWriteArraySet

/**
 * The 8 visual and operational states required for Ana across platforms.
 */
enum class AssistantState(val label: String) {
    IDLE("Ready when you are"),
    LISTENING("Listening…"),
    WAKE_DETECTED("Yes, I'm listening"),
    PROCESSING("Processing…"),
    SPEAKING("Speaking…"),
    PERMISSION_REQUIRED("Permission required"),
    ERROR("Something went wrong"),
    DISABLED("Background listening off")
}

data class AnaUiSnapshot(
    val state: AssistantState = AssistantState.IDLE,
    val statusMessage: String = AssistantState.IDLE.label,
    val lastTranscript: String = "",
    val micLevel: Float = 0f,
    val serviceRunning: Boolean = false,
    val overlayShowing: Boolean = false,
    val wakeWordActive: Boolean = false,
    val doubleClapActive: Boolean = false,
    val modelReady: Boolean = false
)

/**
 * Thread-safe observable state bus connecting MainActivity, AnaForegroundService,
 * FloatingOrbController, and audio detectors.
 */
object AnaStateBus {
    interface Listener {
        fun onSnapshotChanged(snapshot: AnaUiSnapshot)
    }

    private val listeners = CopyOnWriteArraySet<Listener>()

    @Volatile
    var current: AnaUiSnapshot = AnaUiSnapshot()
        private set

    fun addListener(listener: Listener) {
        listeners.add(listener)
        listener.onSnapshotChanged(current)
    }

    fun removeListener(listener: Listener) {
        listeners.remove(listener)
    }

    @Synchronized
    fun update(transform: (AnaUiSnapshot) -> AnaUiSnapshot) {
        val next = transform(current)
        current = next
        for (listener in listeners) {
            listener.onSnapshotChanged(next)
        }
    }

    fun setState(state: AssistantState, message: String? = null) {
        update {
            it.copy(
                state = state,
                statusMessage = message ?: state.label
            )
        }
    }
}
