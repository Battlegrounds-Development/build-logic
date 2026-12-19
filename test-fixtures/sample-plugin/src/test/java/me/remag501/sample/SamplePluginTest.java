package me.remag501.sample;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockbukkit.mockbukkit.MockBukkit;
import org.mockbukkit.mockbukkit.ServerMock;
import org.mockbukkit.mockbukkit.entity.PlayerMock;

/** Smoke test: boots a mock Paper server, loads the plugin and runs its command. */
class SamplePluginTest {

    private ServerMock server;
    private SamplePlugin plugin;

    @BeforeEach
    void setUp() {
        server = MockBukkit.mock();
        plugin = MockBukkit.load(SamplePlugin.class);
    }

    @AfterEach
    void tearDown() {
        MockBukkit.unmock();
    }

    @Test
    void pluginEnables() {
        assertTrue(plugin.isEnabled());
    }

    @Test
    void greetCommandRepliesToPlayer() {
        PlayerMock player = server.addPlayer();

        assertTrue(player.performCommand("greet"));
        assertEquals("Hello from SamplePlugin", player.nextMessage());
        assertNull(player.nextMessage());
    }
}
