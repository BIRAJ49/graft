package com.graft.worker;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;
class TypedCallsTest {
    @Test void findsExplicitAndWildcardReferences() {
        assertTrue(TypedCalls.relevant("import example.auth.Client;", "example.auth.Client"));
        assertTrue(TypedCalls.relevant("import example.auth.*;", "example.auth.Client"));
        assertTrue(TypedCalls.relevant("package example.auth;", "example.auth.Client"));
        assertFalse(TypedCalls.relevant("new Formatter().forTenant(x)", "example.auth.Client"));
    }
}
