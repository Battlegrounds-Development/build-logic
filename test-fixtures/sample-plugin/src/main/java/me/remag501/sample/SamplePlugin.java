package me.remag501.sample;

import org.bukkit.command.Command;
import org.bukkit.command.CommandSender;
import org.bukkit.plugin.java.JavaPlugin;

// Not final: MockBukkit loads plugins through a generated subclass.
public class SamplePlugin extends JavaPlugin {

    @Override
    public void onEnable() {
        getLogger().info(Greeter.greet(getName()));
    }

    @Override
    public boolean onCommand(CommandSender sender, Command command, String label, String[] args) {
        if (!"greet".equalsIgnoreCase(command.getName())) {
            return false;
        }
        sender.sendMessage(Greeter.greet(getName()));
        return true;
    }
}
