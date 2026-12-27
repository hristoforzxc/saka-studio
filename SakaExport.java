// Export the decompiler's own text and its mapping back to the input file.
// @category saka studio
import ghidra.app.decompiler.DecompInterface;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.listing.Function;
import java.io.BufferedWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Base64;

public class SakaExport extends GhidraScript {
    private static String encode(String text) {
        return Base64.getEncoder().encodeToString(text.getBytes(StandardCharsets.UTF_8));
    }

    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        long selected = Long.parseLong(args[1]);
        DecompInterface decompiler = new DecompInterface();
        try (BufferedWriter out = Files.newBufferedWriter(Path.of(args[0]), StandardCharsets.UTF_8)) {
            if (!decompiler.openProgram(currentProgram)) {
                throw new IllegalStateException(decompiler.getLastMessage());
            }
            var functions = currentProgram.getFunctionManager();
            Function preferred = null;
            if (selected >= 0) {
                for (var address : currentProgram.getMemory().locateAddressesForFileOffset(selected)) {
                    preferred = functions.getFunctionContaining(address);
                    if (preferred != null) break;
                }
            }
            if (preferred != null) export(out, decompiler, preferred);
            int count = 0;
            for (Function f : functions.getFunctions(true)) {
                monitor.checkCancelled();
                if (f.equals(preferred) || f.isExternal() || f.isThunk()) continue;
                if (++count > 600) {
                    out.write("LIMIT\n");
                    break;
                }
                export(out, decompiler, f);
            }
            out.write("DONE\n");
        } finally {
            decompiler.dispose();
        }
    }

    private void export(BufferedWriter out, DecompInterface decompiler, Function f) throws Exception {
        var entry = f.getEntryPoint();
        var info = currentProgram.getMemory().getAddressSourceInfo(entry);
        long offset = info == null ? -1 : info.getFileOffset();
        var result = decompiler.decompileFunction(f, 12, monitor);
        boolean ok = result.decompileCompleted() && result.getDecompiledFunction() != null;
        String text = ok ? result.getDecompiledFunction().getC() : result.getErrorMessage();
        if (text == null) text = "No decompiler output";
        out.write(offset + "\t" + entry + "\t" + encode(f.getName(true)) + "\t" +
            (ok ? "C" : "ERROR") + "\t" + encode(text) + "\n");
        out.flush();
    }
}
