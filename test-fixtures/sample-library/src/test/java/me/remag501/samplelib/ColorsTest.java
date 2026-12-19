package me.remag501.samplelib;

import static org.junit.jupiter.api.Assertions.assertTrue;

import org.junit.jupiter.api.Test;

class ColorsTest {

    @Test
    void prefixesMessage() {
        assertTrue(Colors.prefixed("hi").endsWith("hi"));
    }
}
