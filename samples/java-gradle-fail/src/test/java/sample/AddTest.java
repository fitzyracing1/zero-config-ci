package sample;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class AddTest {
    @Test
    void deliberatelyFailing() {
        assertEquals(6, Add.add(2, 3));
    }
}
