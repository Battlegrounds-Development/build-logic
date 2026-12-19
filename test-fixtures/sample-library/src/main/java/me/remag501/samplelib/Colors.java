package me.remag501.samplelib;

import org.bukkit.ChatColor;

/** Example API type compiled against the pinned Paper API. */
public final class Colors {

    private Colors() {
    }

    /**
     * Prefixes a message.
     *
     * @param message text to prefix
     * @return prefixed text
     */
    public static String prefixed(String message) {
        return ChatColor.GOLD + "[BGS] " + ChatColor.RESET + message;
    }
}
