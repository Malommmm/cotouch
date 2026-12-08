package tools.domaingraph;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileVisitResult;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.SimpleFileVisitor;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * Portable zero-process JUnit 5 watermark gate for domain-graph (Fingerprint Spec v1).
 *
 * <p>Copy into your server/test module, adjust package declaration if needed, and ensure
 * {@code docs/domain-graph/_meta/project-profile.json} exists (or set {@code -Ddomain.graph.dir=...}).</p>
 */
class DomainGraphGateTest {

    private static final Set<String> PRUNE_DIRS = Set.of("target", "node_modules", "__pycache__");
    private static final Set<String> GRAPH_GENERATED = Set.of(
            "_meta/graph-state.json", "_meta/code-graph.json", "_meta/scan-cache.json");
    private static final Set<String> GRAPH_EXTS = Set.of(".md", ".json");
    private static final Set<String> GATE_EXTS = Set.of(".py", ".html", ".json");
    private static final ObjectMapper MAPPER = new ObjectMapper();

    @Test
    void fingerprintSpecV1MatchesSharedGoldenVectors(@TempDir Path tempRoot) throws Exception {
        Path repoRoot = resolveRepoRoot();
        JsonNode profile = readJson(repoRoot.resolve(graphDirRel()).resolve("_meta/project-profile.json"));
        String engineDir = textOrNull(profile.get("engineDir"));
        if (engineDir == null) {
            return;
        }
        Path vectorsFile = repoRoot.resolve(engineDir).resolve("domain_graph/fingerprint_vectors.json");
        if (!Files.isRegularFile(vectorsFile)) {
            return;
        }
        JsonNode doc = readJson(vectorsFile);
        int idx = 0;
        for (JsonNode c : doc.get("cases")) {
            Path caseDir = tempRoot.resolve("case_" + (idx++));
            Files.createDirectories(caseDir);
            Iterator<Map.Entry<String, JsonNode>> fields = c.get("files").fields();
            while (fields.hasNext()) {
                Map.Entry<String, JsonNode> entry = fields.next();
                Path target = caseDir.resolve(entry.getKey());
                Files.createDirectories(target.getParent());
                Files.write(target, entry.getValue().asText().getBytes(StandardCharsets.UTF_8));
            }
            Set<String> exts = toLowerSet(c.get("extensions"));
            List<String> actualRels = new ArrayList<>();
            for (String rel : fpWalk(caseDir, c.get("walkBase").asText())) {
                if (exts.contains(extOf(rel))) {
                    actualRels.add(rel);
                }
            }
            Collections.sort(actualRels);
            List<String> expectedRels = toStringList(c.get("expectedRels"));
            assertEquals(expectedRels, actualRels, c.get("name").asText());
            assertEquals(c.get("expectedFingerprint").asText(), fingerprint(caseDir, actualRels), c.get("name").asText());
        }
    }

    @Test
    void threeWatermarksMatchLiveWorkspace() throws Exception {
        Path root = resolveRepoRoot();
        String graphRel = graphDirRel();
        Path graphDir = root.resolve(graphRel);
        JsonNode prof = readJson(graphDir.resolve("_meta/project-profile.json"));
        JsonNode state = readJson(graphDir.resolve("_meta/graph-state.json"));

        boolean requireSiblings = !prof.has("requireSiblings") || prof.get("requireSiblings").asBoolean(true);
        JsonNode sibs = prof.get("siblingRepos");
        if (sibs != null && sibs.isObject()) {
            Iterator<Map.Entry<String, JsonNode>> it = sibs.fields();
            while (it.hasNext()) {
                Map.Entry<String, JsonNode> e = it.next();
                JsonNode scfg = e.getValue();
                boolean optional = scfg.has("optional") && scfg.get("optional").asBoolean(false);
                if (requireSiblings && !optional) {
                    Path sibPath = root.resolve(scfg.get("path").asText()).normalize();
                    assertTrue(Files.isDirectory(sibPath),
                            "Required sibling repo '" + e.getKey() + "' missing at " + sibPath);
                }
            }
        }

        Set<String> monitored = collectMonitoredRels(root, prof, graphRel);
        Set<String> graphFiles = collectGraphRels(root, graphRel);
        Set<String> gateFiles = collectGateRels(root, prof);

        JsonNode repos = state.get("repos");
        JsonNode prim = repos.has("primary") ? repos.get("primary") : repos.get("backend");
        assertEquals(prim.get("monitoredTreeFingerprint").asText(), fingerprint(root, monitored),
                "Monitored source tree drifted from domain-graph watermark; run domain-graph sync --advance-watermark");
        assertEquals(state.get("graphContentFingerprint").asText(), fingerprint(root, graphFiles),
                "Graph content modified after watermark advance; re-run verify --strict-100 and sync --advance-watermark");
        assertEquals(state.get("gateFingerprint").asText(), fingerprint(root, gateFiles),
                "Gate engine or gate files changed without --repin-gate approval");
    }

    private static String graphDirRel() {
        return System.getProperty("domain.graph.dir", "docs/domain-graph").replace('\\', '/').replaceAll("^/+|/+$", "");
    }

    private static Path resolveRepoRoot() {
        Path cur = Path.of("").toAbsolutePath().normalize();
        String g = graphDirRel();
        while (cur != null) {
            if (Files.isRegularFile(cur.resolve(g).resolve("_meta/project-profile.json"))) {
                return cur;
            }
            cur = cur.getParent();
        }
        throw new IllegalStateException("Could not locate " + g + "/_meta/project-profile.json from working directory");
    }

    private static Set<String> collectMonitoredRels(Path root, JsonNode prof, String graphRel) throws IOException {
        List<String> exempt = new ArrayList<>(toStringList(prof.get("exemptPrefixes")));
        exempt.add(graphRel + "/");
        String engineDir = textOrNull(prof.get("engineDir"));
        if (engineDir != null && !engineDir.isBlank()) {
            exempt.add(trimSlashes(engineDir) + "/");
        }
        exempt.addAll(toStringList(prof.get("gateFiles")));

        Set<String> exts = toLowerSet(prof.get("monitoredExtensions"));
        List<String> monDirs = toStringList(prof.get("monitoredDirs"));
        Set<String> monFiles = new HashSet<>(toStringList(prof.get("monitoredFiles")));
        Set<String> out = new TreeSet<>();

        for (String d : monDirs) {
            String base = trimSlashes(d);
            for (String rel : fpWalk(root, base)) {
                if (isMonitored(rel, monDirs, monFiles, exts, exempt)) {
                    out.add(rel);
                }
            }
        }
        for (String f : monFiles) {
            if (Files.isRegularFile(root.resolve(f)) && isMonitored(f, monDirs, monFiles, exts, exempt)) {
                out.add(f);
            }
        }
        return out;
    }

    private static boolean isMonitored(String rel, List<String> monDirs, Set<String> monFiles,
                                       Set<String> exts, List<String> exempt) {
        if (fpSkip(rel)) {
            return false;
        }
        for (String ex : exempt) {
            if (rel.equals(ex) || rel.startsWith(ex)) {
                return false;
            }
        }
        if (monFiles.contains(rel)) {
            return true;
        }
        if (!exts.contains(extOf(rel))) {
            return false;
        }
        for (String d : monDirs) {
            if (rel.startsWith(trimSlashes(d) + "/")) {
                return true;
            }
        }
        return false;
    }

    private static Set<String> collectGraphRels(Path root, String graphRel) throws IOException {
        Set<String> out = new TreeSet<>();
        String prefix = graphRel + "/";
        for (String rel : fpWalk(root, graphRel)) {
            String sub = rel.startsWith(prefix) ? rel.substring(prefix.length()) : rel;
            if (GRAPH_EXTS.contains(extOf(rel)) && !GRAPH_GENERATED.contains(sub)) {
                out.add(rel);
            }
        }
        return out;
    }

    private static Set<String> collectGateRels(Path root, JsonNode prof) throws IOException {
        Set<String> out = new TreeSet<>();
        String engineDir = textOrNull(prof.get("engineDir"));
        if (engineDir != null && !engineDir.isBlank()) {
            for (String rel : fpWalk(root, trimSlashes(engineDir))) {
                if (GATE_EXTS.contains(extOf(rel))) {
                    out.add(rel);
                }
            }
        }
        for (String g : toStringList(prof.get("gateFiles"))) {
            if (Files.isRegularFile(root.resolve(g)) && !fpSkip(g)) {
                out.add(g);
            }
        }
        return out;
    }

    private static boolean fpSkip(String relPosix) {
        String[] parts = relPosix.split("/");
        if (parts[parts.length - 1].startsWith("~$")) {
            return true;
        }
        for (int i = 0; i < parts.length; i++) {
            if (parts[i].startsWith(".")) {
                return true;
            }
            if (i < parts.length - 1 && PRUNE_DIRS.contains(parts[i])) {
                return true;
            }
        }
        return false;
    }

    private static List<String> fpWalk(Path root, String baseRel) throws IOException {
        Path base = baseRel == null || baseRel.isEmpty() ? root : root.resolve(baseRel);
        List<String> out = new ArrayList<>();
        if (!Files.isDirectory(base)) {
            return out;
        }
        Files.walkFileTree(base, new SimpleFileVisitor<>() {
            @Override
            public FileVisitResult preVisitDirectory(Path dir, BasicFileAttributes attrs) {
                if (!dir.equals(base)) {
                    String name = dir.getFileName().toString();
                    if (name.startsWith(".") || PRUNE_DIRS.contains(name)) {
                        return FileVisitResult.SKIP_SUBTREE;
                    }
                }
                return FileVisitResult.CONTINUE;
            }

            @Override
            public FileVisitResult visitFile(Path file, BasicFileAttributes attrs) {
                String rel = root.relativize(file).toString().replace('\\', '/');
                if (!fpSkip(rel)) {
                    out.add(rel);
                }
                return FileVisitResult.CONTINUE;
            }
        });
        Collections.sort(out);
        return out;
    }

    private static String fileDigest(Path path) throws IOException {
        byte[] raw = Files.readAllBytes(path);
        String name = path.getFileName().toString().toLowerCase(Locale.ROOT);
        if (!name.endsWith(".docx")) {
            ByteArrayOutputStream bos = new ByteArrayOutputStream(raw.length);
            for (int i = 0; i < raw.length; i++) {
                if (raw[i] == '\r' && i + 1 < raw.length && raw[i + 1] == '\n') {
                    continue;
                }
                bos.write(raw[i]);
            }
            raw = bos.toByteArray();
        }
        return sha256Hex(raw);
    }

    private static String fingerprint(Path root, Iterable<String> rels) throws IOException {
        TreeSet<String> sorted = new TreeSet<>();
        for (String r : rels) {
            sorted.add(r);
        }
        MessageDigest outer = newSha256();
        for (String rel : sorted) {
            String line = rel + "\0" + fileDigest(root.resolve(rel)) + "\n";
            outer.update(line.getBytes(StandardCharsets.UTF_8));
        }
        return toHex(outer.digest());
    }

    private static MessageDigest newSha256() {
        try {
            return MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static String sha256Hex(byte[] bytes) {
        return toHex(newSha256().digest(bytes));
    }

    private static String toHex(byte[] digest) {
        StringBuilder sb = new StringBuilder(digest.length * 2);
        for (byte b : digest) {
            sb.append(String.format("%02x", b));
        }
        return sb.toString();
    }

    private static String extOf(String rel) {
        int slash = rel.lastIndexOf('/');
        String name = slash >= 0 ? rel.substring(slash + 1) : rel;
        int dot = name.lastIndexOf('.');
        return dot >= 0 ? name.substring(dot).toLowerCase(Locale.ROOT) : "";
    }

    private static String trimSlashes(String s) {
        return s.replace('\\', '/').replaceAll("^/+|/+$", "");
    }

    private static String textOrNull(JsonNode node) {
        return node == null || node.isNull() ? null : node.asText();
    }

    private static JsonNode readJson(Path p) throws IOException {
        return MAPPER.readTree(Files.readString(p, StandardCharsets.UTF_8));
    }

    private static List<String> toStringList(JsonNode arr) {
        if (arr == null || !arr.isArray()) {
            return List.of();
        }
        List<String> out = new ArrayList<>();
        arr.forEach(n -> out.add(n.asText()));
        return out;
    }

    private static Set<String> toLowerSet(JsonNode arr) {
        Set<String> out = new HashSet<>();
        for (String s : toStringList(arr)) {
            out.add(s.toLowerCase(Locale.ROOT));
        }
        return out;
    }
}
