package me.remag501.sample;

import org.bukkit.plugin.java.JavaPlugin;

public final class SamplePlugin extends JavaPlugin {

    @Override
    public void onEnable() {
        getLogger().info(Greeter.greet(getName()));
    }
}
