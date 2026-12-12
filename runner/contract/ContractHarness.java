import java.io.BufferedReader;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.nio.charset.StandardCharsets;
import java.util.HexFormat;

/**
 * Trusted child harness. It never decides pass or fail: it reads cases from stdin, calls the
 * untrusted demo.ShortCode once per case and writes one verdict line per case to stdout.
 * runner/contract/run_contract.py computes the expectations itself and judges the transcript.
 */
public final class ContractHarness {
    public static void main(String[] args) throws Exception {
        PrintStream out = new PrintStream(new FileOutputStream(FileDescriptor.out), false, StandardCharsets.US_ASCII);
        System.setOut(System.err); // Ordinary candidate prints must not reach the transcript.
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.US_ASCII));
        String nonce = in.readLine();
        int count = Integer.parseInt(in.readLine());
        String[] ids = new String[count];
        String[] inputs = new String[count];
        for (int i = 0; i < count; i++) {
            String[] parts = in.readLine().split(" ", -1);
            ids[i] = parts[0];
            inputs[i] = parts[1].equals("N") ? null : new String(HexFormat.of().parseHex(parts[2]), StandardCharsets.UTF_8);
        }
        // Loading the class runs the candidate's static initializer, so do it only after reading input.
        Method isValid = Class.forName("demo.ShortCode").getMethod("isValid", String.class);
        if (!Modifier.isStatic(isValid.getModifiers()) || isValid.getReturnType() != boolean.class) {
            throw new IllegalStateException("demo.ShortCode.isValid must be static boolean isValid(String)");
        }
        out.println("BEGIN " + nonce);
        for (int i = 0; i < count; i++) {
            String verdict;
            try {
                verdict = (Boolean) isValid.invoke(null, inputs[i]) ? "T" : "F";
            } catch (InvocationTargetException failure) {
                verdict = "E";
            }
            out.println(ids[i] + " " + verdict);
        }
        out.println("END " + nonce + " " + count);
        out.flush();
        Runtime.getRuntime().halt(out.checkError() ? 1 : 0); // Skip candidate shutdown hooks.
    }
}
