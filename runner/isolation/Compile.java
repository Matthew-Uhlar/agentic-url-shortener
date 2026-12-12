import java.io.DataOutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import javax.tools.ToolProvider;

/** Trusted compiler adapter. The only writable class directory is guest tmpfs. */
public final class Compile {
    public static void main(String[] args) throws IOException {
        Path output = Path.of("/tmp/classes");
        Files.createDirectory(output);
        var options = new java.util.ArrayList<>(List.of(
                "-source", "21", "-target", "21", "-proc:none", "-implicit:none", "-g:none",
                "-encoding", "UTF-8", "-classpath", "/classes", "-sourcepath", "/work",
                "-d", output.toString()));
        options.addAll(Files.exists(Path.of("/work/WorkspaceContract.java"))
                ? List.of("/work/WorkspaceContract.java", "/work/ReviewerLinks.java", "/work/Destinations.java")
                : List.of("/work/Probe.java", "/work/ShortCode.java"));
        int rc = ToolProvider.getSystemJavaCompiler().run(null, System.err, System.err,
                options.toArray(String[]::new));
        if (rc != 0) {
            System.exit(1);
        }
        List<Path> files;
        try (var paths = Files.walk(output)) {
            files = paths.filter(Files::isRegularFile).sorted().limit(33).toList();
        }
        if (files.size() < 2 || files.size() > 32) {
            throw new IOException("compiled class count outside supported bounds");
        }
        DataOutputStream data = new DataOutputStream(System.out);
        data.writeInt(files.size());
        for (Path file : files) {
            if (!file.getParent().equals(output.resolve("demo"))) {
                throw new IOException("unexpected class package");
            }
            long size = Files.size(file);
            if (size < 4 || size > 131072) {
                throw new IOException("compiled class size outside supported bounds");
            }
            data.writeUTF(file.getFileName().toString());
            data.writeInt((int) size);
            Files.copy(file, data);
        }
        data.flush();
    }
}
