// Isolated preview only: never loads, stores or reuses an owner's signing key.
// The package id is separate from the Gradle release. Use the Gradle release
// lane, not this throwaway signature, for a distribution that takes updates.
import com.android.apksig.ApkSigner;
import com.android.apksig.ApkVerifier;
import java.io.File;
import java.math.BigInteger;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.KeyPairGenerator;
import java.security.SecureRandom;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.Date;
import java.util.List;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;
import java.util.zip.ZipOutputStream;
import org.bouncycastle.asn1.x500.X500Name;
import org.bouncycastle.cert.jcajce.JcaX509CertificateConverter;
import org.bouncycastle.cert.jcajce.JcaX509v3CertificateBuilder;
import org.bouncycastle.operator.jcajce.JcaContentSignerBuilder;

public class PreviewApk {
    public static void main(String[] args) throws Exception {
        var base = Path.of("base.apk");
        var unsigned = Path.of("unsigned.apk");
        var signed = new File("XASS-Android-0.22.0-preview.apk");
        try (ZipFile zip = new ZipFile(base.toFile());
             var out = new ZipOutputStream(Files.newOutputStream(unsigned))) {
            for (var entry : java.util.Collections.list(zip.entries())) {
                if (!List.of("AndroidManifest.xml", "resources.arsc", "res/drawable/xass_icon.xml")
                        .contains(entry.getName())) throw new Exception("Unexpected resource");
                var target = new ZipEntry(entry.getName());
                if (entry.getMethod() == ZipEntry.STORED || entry.getName().equals("resources.arsc")) {
                    target.setMethod(ZipEntry.STORED);
                    target.setSize(entry.getSize());
                    target.setCrc(entry.getCrc());
                }
                out.putNextEntry(target);
                try (var source = zip.getInputStream(entry)) { source.transferTo(out); }
                out.closeEntry();
            }
            out.putNextEntry(new ZipEntry("classes.dex"));
            Files.copy(Path.of("dex", "classes.dex"), out);
            out.closeEntry();
        }
        var generator = KeyPairGenerator.getInstance("RSA");
        generator.initialize(3072);
        var key = generator.generateKeyPair();
        var name = new X500Name("CN=XASS Local Preview");
        var now = Instant.now();
        var cert = new JcaX509v3CertificateBuilder(name, new BigInteger(128, new SecureRandom()).add(BigInteger.ONE),
                Date.from(now.minus(1, ChronoUnit.DAYS)), Date.from(now.plus(3650, ChronoUnit.DAYS)), name,
                key.getPublic()).build(new JcaContentSignerBuilder("SHA256withRSA").build(key.getPrivate()));
        var certificate = new JcaX509CertificateConverter().getCertificate(cert);
        var config = new ApkSigner.SignerConfig.Builder("preview", key.getPrivate(), List.of(certificate)).build();
        new ApkSigner.Builder(List.of(config)).setInputApk(unsigned.toFile()).setOutputApk(signed)
                .setMinSdkVersion(23).setV1SigningEnabled(true).setV2SigningEnabled(true).setV3SigningEnabled(true)
                .setV4SigningEnabled(false).setAlignmentPreserved(false).build().sign();
        var result = new ApkVerifier.Builder(signed).build().verify();
        if (!result.isVerified() || !result.isVerifiedUsingV1Scheme() ||
                !result.isVerifiedUsingV2Scheme() || !result.isVerifiedUsingV3Scheme())
            throw new Exception("Failed APK verification: " + result.getErrors());
        System.out.println("Preview APK signatures verified: v1, v2, v3");
    }
}
