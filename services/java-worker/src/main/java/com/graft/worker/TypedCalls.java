package com.graft.worker;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.openrewrite.InMemoryExecutionContext;
import org.openrewrite.java.JavaIsoVisitor;
import org.openrewrite.java.JavaParser;
import org.openrewrite.java.tree.J;
import org.openrewrite.java.tree.JavaType;
import org.openrewrite.java.tree.TypeUtils;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.stream.Stream;

/** Indexes a bounded call family and applies a lossless, type-checked method rename. */
public final class TypedCalls {
    private TypedCalls() {}

    private record Site(String path, String symbol, String receiver_type, String signature,
                        String argument, String role, String status) {}

    public static void main(String[] args) throws Exception {
        if (args.length != 7 || !(args[0].equals("index") || args[0].equals("rename"))) {
            throw new IllegalArgumentException("Usage: index|rename REACTOR CLIENT_JAR OWNER OLD_METHOD NEW_METHOD REPORT");
        }
        Path root = Path.of(args[1]).toAbsolutePath().normalize();
        Path classpath = Path.of(args[2]);
        String owner = args[3];
        String sourceMethod = args[4];
        String replacement = args[5];
        Path report = Path.of(args[6]);
        boolean rename = args[0].equals("rename");

        List<Path> sources;
        try (Stream<Path> paths = Files.walk(root)) {
            sources = paths.filter(Files::isRegularFile)
                .filter(path -> root.relativize(path).toString().matches("[^/]+/src/main/java/.*\\.java"))
                .sorted().toList();
        }
        List<Site> sites = new ArrayList<>();
        var parser = JavaParser.fromJavaVersion().classpath(List.of(classpath)).build();
        var context = new InMemoryExecutionContext(error -> { throw new IllegalStateException(error); });
        try (var parsed = parser.parse(sources, root, context)) {
            for (var source : parsed.toList()) {
                String path = source.getSourcePath().toString();
                String original = Files.readString(root.resolve(path));
                if (!(source instanceof J.CompilationUnit unit)) {
                    if (relevant(original, owner)) {
                        sites.add(new Site(path, path, owner, sourceMethod + "(java.lang.String)",
                            "", "", "unresolved_type_attribution"));
                    }
                    continue;
                }
                var visitor = new JavaIsoVisitor<Void>() {
                    @Override
                    public J.MethodInvocation visitMethodInvocation(J.MethodInvocation call, Void ignored) {
                        var invocation = super.visitMethodInvocation(call, ignored);
                        String name = invocation.getSimpleName();
                        if (!name.equals(sourceMethod) && !name.equals(replacement)) {
                            return invocation;
                        }
                        JavaType.Method type = invocation.getMethodType();
                        var method = getCursor().firstEnclosing(J.MethodDeclaration.class);
                        var callerType = method == null ? null : method.getMethodType();
                        String symbol = callerType == null ? path :
                            callerType.getDeclaringType().getFullyQualifiedName() + "#" + method.getSimpleName();
                        String signature = name + "(java.lang.String)";
                        if (type == null || type.getDeclaringType() instanceof JavaType.Unknown) {
                            if (relevant(original, owner)) {
                                sites.add(new Site(path, symbol, owner, signature, "", "", "unresolved_type_attribution"));
                            }
                            return invocation;
                        }
                        if (!TypeUtils.isOfClassType(type.getDeclaringType(), owner) ||
                            type.getParameterTypes().size() != 1 ||
                            !TypeUtils.isOfClassType(type.getParameterTypes().getFirst(), "java.lang.String") ||
                            invocation.getArguments().size() != 1) {
                            return invocation;
                        }
                        var argument = invocation.getArguments().getFirst();
                        var id = argument instanceof J.Identifier identifier ? identifier : null;
                        boolean tenant = id != null && id.getSimpleName().equals("tenantId") &&
                            isMethodParameter(method, id);
                        sites.add(new Site(path, symbol, owner, signature,
                            id == null ? "" : id.getSimpleName(), tenant ? "tenant_id" : "",
                            tenant ? "attributed" : "ambiguous_binding"));
                        if (rename && tenant && name.equals(sourceMethod)) {
                            return invocation.withName(invocation.getName().withSimpleName(replacement));
                        }
                        return invocation;
                    }
                };
                if (rename) {
                    var transformed = (J.CompilationUnit) visitor.visitNonNull(unit, null);
                    String changed = transformed.printAll();
                    if (!original.equals(changed)) {
                        Files.writeString(root.resolve(path), changed);
                    }
                } else {
                    visitor.visit(unit, null);
                }
            }
        }
        new ObjectMapper().writeValue(report.toFile(), sites);
    }

    static boolean relevant(String source, String owner) {
        String pkg = owner.substring(0, owner.lastIndexOf('.'));
        return source.contains(owner) || source.contains(pkg + ".*") || source.contains("package " + pkg + ";");
    }

    private static boolean isMethodParameter(J.MethodDeclaration method, J.Identifier id) {
        if (method == null || id.getFieldType() == null) {
            return false;
        }
        for (var parameter : method.getParameters()) {
            if (parameter instanceof J.VariableDeclarations declaration) {
                for (var variable : declaration.getVariables()) {
                    if (id.getFieldType().equals(variable.getVariableType())) {
                        return true;
                    }
                }
            }
        }
        return false;
    }
}
