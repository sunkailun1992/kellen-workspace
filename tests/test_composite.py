"""Gradle fixture checks run with WORKSPACE_GRADLE_TESTS=1 (no network dependencies)."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "repos.json").read_text())
JAVA = [r for r in MANIFEST["repositories"] if r["kind"].startswith("java-")]
SERVICES = [r for r in JAVA if r["kind"] == "java-service"]


class RunConfigurationTests(unittest.TestCase):
    def test_service_gradle_launchers_are_not_generated_for_native_idea_workflow(self):
        for repo in SERVICES:
            self.assertFalse((ROOT / '.run' / f"{repo['name']}.run.xml").exists())
        self.assertNotIn('prepareObserved', (ROOT / 'build.gradle').read_text())


@unittest.skipUnless(os.environ.get("WORKSPACE_GRADLE_TESTS") == "1", "set WORKSPACE_GRADLE_TESTS=1 for Gradle integration fixtures")
class CompositeIntegrationTests(unittest.TestCase):
    def test_observability_only_changes_selected_service_runtime(self):
        self.create_builds()
        shutil.copy2(ROOT / 'scripts/observability.init.gradle', self.root / 'scripts/observability.init.gradle')
        with (self.root / 'rag/build.gradle').open('a') as stream:
            stream.write("""
tasks.register('assertObservedRuntime') {
    doLast {
        def runtime = tasks.named('bootRun').get()
        assert !runtime.jvmArgs.any { it.startsWith('-javaagent:') }
        assert runtime.actions.size() > tasks.named('plainJava').get().actions.size()
        assert !tasks.named('test').get().jvmArgs.any { it.startsWith('-javaagent:') }
        println 'OBSERVED preflight deferred until runtime only'
    }
}
tasks.register('plainJava', JavaExec)
""")
        environment = dict(os.environ, FLEET_OBSERVABILITY_SERVICE='rag')
        result = subprocess.run([str(self.root / 'gradlew'), '--offline', '--console=plain',
                                 '--init-script', str(self.root / 'scripts/observability.init.gradle'),
                                 ':rag:assertObservedRuntime'], cwd=self.root, env=environment,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=240)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('OBSERVED preflight deferred until runtime only', result.stdout)

    def test_observability_rejects_gradle_overrides_before_starting_jvm(self):
        self.create_builds()
        shutil.copy2(ROOT / 'scripts/observability.init.gradle', self.root / 'scripts/observability.init.gradle')
        build = self.root / 'rag/build.gradle'
        original = build.read_text()
        for index, addition in enumerate(("args '--logging.structured.json.include=SYNTHETIC_PRIVATE_OVERRIDE'",
                         "jvmArgs '-javaagent:/SYNTHETIC_PRIVATE_OVERRIDE.jar'",
                         "jvmArgs '-Dsecurity.actuator.token=SYNTHETIC_PRIVATE_OVERRIDE'")):
            build.write_text(original + "\ntasks.named('bootRun') { " + addition + " }\n")
            result = self.gradle('-I', 'scripts/observability.init.gradle', ':rag:bootRun')
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('既有 JVM/业务参数覆盖受控观测配置', result.stdout, f'override case {index}')
            self.assertNotIn('SYNTHETIC_PRIVATE_OVERRIDE', result.stdout)
        # 只听本机这类差别由受管配置给网关，不许参数盖过去；别的服务自己的监听地址不管。
        with (self.root / 'gateway/build.gradle').open('a') as stream:
            stream.write("\ntasks.named('bootRun') { args '--server.address=0.0.0.0' }\n")
        result = self.gradle('-I', 'scripts/observability.init.gradle', ':gateway:bootRun')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('既有 JVM/业务参数覆盖受控观测配置', result.stdout)
        build.write_text(original + "\ntasks.named('bootRun') { jvmArgs '-Xmx64m', '-agentlib:jdwp=transport=dt_socket,server=y,suspend=n,address=127.0.0.1:0'; args '--business.fixture=ok', '--server.address=127.0.0.1' }\n")
        result = self.gradle('-I', 'scripts/observability.init.gradle', ':rag:bootRun')
        self.assertNotEqual(result.returncode, 0)
        # 普通业务/调试参数通过冲突门禁，但缺私有 binding 必须在 JVM 前明确失败。
        self.assertIn('观测启动前校验失败', result.stdout)
        self.assertNotIn('既有 JVM/业务参数覆盖受控观测配置', result.stdout)

    def test_bound_os_secret_only_reaches_selected_javaexec_and_not_properties_or_test_jvm(self):
        self.create_builds()
        shutil.copy2(ROOT/'scripts/observability.init.gradle',self.root/'scripts/observability.init.gradle')
        secret='SYNTHETIC_BOUND_MODEL_KEY'
        source=self.root.resolve()/'service-source.json';source.write_text(json.dumps({'GITHUB_RAG_QWEN_API_KEY':secret}));source.chmod(0o600)
        import hashlib
        receipt={'jvm_arguments':[],'service_environment':{'path':str(source),'sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'keys':['GITHUB_RAG_QWEN_API_KEY']}}
        (self.root/'scripts/prepare-observed.py').write_text('import json; print('+repr(json.dumps(receipt))+')')
        (self.root/'rag/src/main/java/fixture/App.java').write_text('package fixture; public class App { public static void main(String[] a){if(!"SYNTHETIC_BOUND_MODEL_KEY".equals(System.getenv("GITHUB_RAG_QWEN_API_KEY")) || System.getProperty("GITHUB_RAG_QWEN_API_KEY")!=null)throw new IllegalStateException("CHILD_SCOPE_FAILED");System.out.println("SCOPED_OS_ENV_OK");}}')
        with (self.root/'rag/build.gradle').open('a')as f:
            f.write("\ntasks.named('bootRun') { dependsOn classes; classpath=sourceSets.main.runtimeClasspath }\n")
            f.write("tasks.register('assertOsScope') { doLast { if(System.getenv('GITHUB_RAG_QWEN_API_KEY')!=null || tasks.named('test').get().environment.containsKey('GITHUB_RAG_QWEN_API_KEY'))throw new GradleException('PARENT_SCOPE_FAILED'); println 'PARENT_SCOPE_OK' } }\n")
        import sys
        sys.path.insert(0,str(ROOT/'scripts'))
        import observability_runtime
        environment=observability_runtime.controlled_environment(os.environ,service='rag')
        result=subprocess.run([str(self.root/'gradlew'),'--offline','--console=plain','--no-daemon','-I','scripts/observability.init.gradle',':rag:assertOsScope',':rag:bootRun'],cwd=self.root,env=environment,text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=240)
        self.assertEqual(result.returncode,0,result.stdout)
        self.assertIn('PARENT_SCOPE_OK',result.stdout);self.assertIn('SCOPED_OS_ENV_OK',result.stdout);self.assertNotIn(secret,result.stdout)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="workspace 空格 ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "工作区"
        self.root.mkdir()
        for name in ("settings.gradle", "build.gradle", "gradle.properties", "repos.json", "gradlew", "gradlew.bat"):
            shutil.copy2(ROOT / name, self.root / name)
        shutil.copytree(ROOT / "gradle", self.root / "gradle")
        if (ROOT / ".run").is_dir():
            shutil.copytree(ROOT / ".run", self.root / ".run")
        (self.root / "scripts").mkdir()
        shutil.copy2(ROOT / "scripts/verify-composite.gradle", self.root / "scripts/verify-composite.gradle")

    def gradle(self, *args):
        return subprocess.run([str(self.root / "gradlew"), "--offline", "--console=plain", "--no-configuration-cache", *args],
                              cwd=self.root, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=240)

    def create_builds(self):
        for repo in JAVA:
            path = self.root / repo["name"]
            path.mkdir()
            (path / "settings.gradle").write_text(f"rootProject.name = '{repo['name']}'\n")
            (path / "build.gradle").write_text("plugins { id 'java-library' }\ngroup = 'com'\nversion = '1.0'\n")
            source = path / "src/main/java/fixture"
            source.mkdir(parents=True)
            if repo["kind"] == "java-library":
                cls = "Utils" if repo["name"] == "utils" else "RpcApi"
                (source / f"{cls}.java").write_text(f"package fixture; public class {cls} {{}}\n")
                if repo["name"] == "utils":
                    with (path / "settings.gradle").open("a") as stream:
                        stream.write("include 'fleet-observability'\n")
                    lightweight = path / "fleet-observability"
                    lightweight.mkdir()
                    (lightweight / "build.gradle").write_text("plugins { id 'java-library' }\ngroup = 'com'\nversion = '1.0'\n")
                    lightweight_source = lightweight / "src/main/java/fixture"
                    lightweight_source.mkdir(parents=True)
                    (lightweight_source / "FleetObservation.java").write_text("package fixture; public class FleetObservation {}\n")
                    with (path / "settings.gradle").open("a") as stream:
                        stream.write("include 'traffic-canary'\n")
                    canary = path / "traffic-canary"
                    canary.mkdir()
                    (canary / "build.gradle").write_text("plugins { id 'java-library' }\ngroup = 'com'\nversion = '1.0'\n")
                    canary_source = canary / "src/main/java/fixture"
                    canary_source.mkdir(parents=True)
                    (canary_source / "CanaryRouting.java").write_text("package fixture; public class CanaryRouting {}\n")
                    with (path / "settings.gradle").open("a") as stream:
                        stream.write("include 'fleet-identity'\n")
                    identity = path / "fleet-identity"
                    identity.mkdir()
                    (identity / "build.gradle").write_text("plugins { id 'java-library' }\ngroup = 'com'\nversion = '1.0'\n")
                    identity_source = identity / "src/main/java/fixture"
                    identity_source.mkdir(parents=True)
                    (identity_source / "WorkloadIdentity.java").write_text("package fixture; public class WorkloadIdentity {}\n")
                    with (path / "settings.gradle").open("a") as stream:
                        stream.write("include 'fleet-test-support'\n")
                    test_support = path / "fleet-test-support"
                    test_support.mkdir()
                    (test_support / "build.gradle").write_text("plugins { id 'java-library' }\ngroup = 'com'\nversion = '1.0'\n")
                    test_support_source = test_support / "src/main/java/fixture"
                    test_support_source.mkdir(parents=True)
                    (test_support_source / "SharedPostgres.java").write_text("package fixture; public class SharedPostgres {}\n")
                    with (path / "settings.gradle").open("a") as stream:
                        stream.write("include 'fleet-resilience'\n")
                    resilience = path / "fleet-resilience"
                    resilience.mkdir()
                    (resilience / "build.gradle").write_text("plugins { id 'java-library' }\ngroup = 'com'\nversion = '1.0'\n")
                    resilience_source = resilience / "src/main/java/fixture"
                    resilience_source.mkdir(parents=True)
                    (resilience_source / "FleetResilience.java").write_text("package fixture; public class FleetResilience {}\n")
            else:
                (source / "App.java").write_text("package fixture; public class App { Utils u; RpcApi r; }\n")
                with (path / "build.gradle").open("a") as f:
                    f.write(f"repositories {{ maven {{ url = uri('{(self.root / 'fixture-maven').as_uri()}') }} }}\n")
                    f.write("""
dependencies {
    implementation 'com:utils:999.0'
    implementation 'com:rpc-api:999.0'
    implementation 'com.kellen:utils:1.0'
    implementation 'com.kellen:rpc-api:1.0'
}
tasks.register('bootRun', JavaExec) { mainClass = 'fixture.App' }
tasks.register('assertWorkspace') {
    doLast {
        assert tasks.named('bootRun').get().workingDir.canonicalFile == projectDir.canonicalFile
        def dependencies = configurations.compileClasspath.incoming.resolutionResult.allDependencies
        ['utils', 'rpc-api'].each { artifact ->
            def personal = dependencies.find { it.requested.displayName == "com:${artifact}:999.0" }
            def company = dependencies.find { it.requested.displayName == "com.kellen:${artifact}:1.0" }
            assert personal.selected.id instanceof org.gradle.api.artifacts.component.ProjectComponentIdentifier
            assert company.selected.id instanceof org.gradle.api.artifacts.component.ModuleComponentIdentifier
            assert company.selected.moduleVersion.group == 'com.kellen'
        }
        println "VERIFIED ${project.name}: source SDKs, company modules, project workingDir"
    }
}
""")
        for artifact in ("utils", "rpc-api"):
            version = self.root / "fixture-maven/com/kellen" / artifact / "1.0"
            version.mkdir(parents=True)
            with zipfile.ZipFile(version / f"{artifact}-1.0.jar", "w"):
                pass
            (version / f"{artifact}-1.0.pom").write_text(f"<project><modelVersion>4.0.0</modelVersion><groupId>com.kellen</groupId><artifactId>{artifact}</artifactId><version>1.0</version></project>")

    def test_missing_repository_has_bootstrap_instruction(self):
        result = self.gradle("verifyWorkspace")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("./scripts/bootstrap.sh", result.stdout)
        self.assertIn("utils", result.stdout)
        self.assertNotIn("BUILD SUCCESSFUL", result.stdout)

    def test_all_java_builds_compile_and_only_personal_sdks_substitute(self):
        self.create_builds()
        result = self.gradle("-I", "scripts/verify-composite.gradle", "verifyWorkspace", "compileAllJava",
                             *[task for r in SERVICES for task in (f":{r['name']}:assertWorkspace", f":{r['name']}:verifyCompositeModel")])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("11 Java", result.stdout)
        for repo in SERVICES:
            self.assertIn(f"VERIFIED {repo['name']}:", result.stdout)
            self.assertIn(f"{repo['name']}: bootRun workingDir=projectDir", result.stdout)
            self.assertIn(f"{repo['name']}: verified 2 personal SDK source dependencies, 2 company module dependencies", result.stdout)
        for repo in JAVA:
            self.assertTrue((self.root / repo["name"] / "build/classes/java/main/fixture").is_dir())

    def test_lightweight_observability_uses_utils_subproject_and_preserves_company_module(self):
        self.create_builds()
        company = self.root / "fixture-maven/com/kellen/fleet-observability/1.0"
        company.mkdir(parents=True)
        with zipfile.ZipFile(company / "fleet-observability-1.0.jar", "w"):
            pass
        (company / "fleet-observability-1.0.pom").write_text("<project><modelVersion>4.0.0</modelVersion><groupId>com.kellen</groupId><artifactId>fleet-observability</artifactId><version>1.0</version></project>")
        (self.root / "gateway/src/main/java/fixture/GatewayObservation.java").write_text("package fixture; public class GatewayObservation { FleetObservation observation; }\n")
        with (self.root / "gateway/build.gradle").open("a") as stream:
            stream.write("""
dependencies {
    implementation 'com:fleet-observability:999.0'
    implementation 'com.kellen:fleet-observability:1.0'
}
tasks.register('assertLightweightWorkspace') {
    doLast {
        def dependencies = configurations.compileClasspath.incoming.resolutionResult.allDependencies
        def personal = dependencies.find { it.requested.displayName == 'com:fleet-observability:999.0' }
        def company = dependencies.find { it.requested.displayName == 'com.kellen:fleet-observability:1.0' }
        assert personal.selected.id instanceof org.gradle.api.artifacts.component.ProjectComponentIdentifier
        assert personal.selected.id.projectPath == ':fleet-observability'
        assert company.selected.id instanceof org.gradle.api.artifacts.component.ModuleComponentIdentifier
        assert company.selected.moduleVersion.group == 'com.kellen'
        println 'VERIFIED lightweight source subproject; company module retained'
    }
}
""")
        result = self.gradle(':gateway:compileJava', ':gateway:assertLightweightWorkspace')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('VERIFIED lightweight source subproject; company module retained', result.stdout)
        self.assertTrue((self.root / 'utils/fleet-observability/build/classes/java/main/fixture/FleetObservation.class').is_file())

    def test_fleet_identity_uses_utils_subproject_without_maven_local(self):
        """服务身份第二期：网关不经 utils、按坐标直接依赖 com:fleet-identity，组合构建要换成 utils 的子项目（CI 里没有私服可拉）。"""
        self.create_builds()
        (self.root / "gateway/src/main/java/fixture/GatewayIdentity.java").write_text(
            "package fixture; public class GatewayIdentity { WorkloadIdentity identity; }\n")
        with (self.root / "gateway/build.gradle").open("a") as stream:
            stream.write("""
dependencies {
    implementation 'com:fleet-identity:999.0'
}
tasks.register('assertIdentityWorkspace') {
    doLast {
        def dependency = configurations.compileClasspath.incoming.resolutionResult.allDependencies
                .find { it.requested.displayName == 'com:fleet-identity:999.0' }
        assert dependency.selected.id instanceof org.gradle.api.artifacts.component.ProjectComponentIdentifier
        assert dependency.selected.id.projectPath == ':fleet-identity'
        println 'VERIFIED fleet-identity source subproject'
    }
}
""")
        result = self.gradle(':gateway:compileJava', ':gateway:assertIdentityWorkspace')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('VERIFIED fleet-identity source subproject', result.stdout)
        self.assertTrue((self.root / 'utils/fleet-identity/build/classes/java/main/fixture/WorkloadIdentity.class').is_file())

    def test_fleet_test_support_uses_utils_subproject_without_maven_local(self):
        """容器集成测试：各服务的 integrationTest 按坐标依赖 com:fleet-test-support，组合构建要换成 utils 的子项目（CI 里没有私服可拉）。"""
        self.create_builds()
        (self.root / "gateway/src/main/java/fixture/GatewayContainers.java").write_text(
            "package fixture; public class GatewayContainers { SharedPostgres postgres; }\n")
        with (self.root / "gateway/build.gradle").open("a") as stream:
            stream.write("""
dependencies {
    implementation 'com:fleet-test-support:999.0'
}
tasks.register('assertTestSupportWorkspace') {
    doLast {
        def dependency = configurations.compileClasspath.incoming.resolutionResult.allDependencies
                .find { it.requested.displayName == 'com:fleet-test-support:999.0' }
        assert dependency.selected.id instanceof org.gradle.api.artifacts.component.ProjectComponentIdentifier
        assert dependency.selected.id.projectPath == ':fleet-test-support'
        println 'VERIFIED fleet-test-support source subproject'
    }
}
""")
        result = self.gradle(':gateway:compileJava', ':gateway:assertTestSupportWorkspace')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('VERIFIED fleet-test-support source subproject', result.stdout)
        self.assertTrue((self.root / 'utils/fleet-test-support/build/classes/java/main/fixture/SharedPostgres.class').is_file())

    def test_fleet_resilience_uses_utils_subproject_without_maven_local(self):
        """服务韧性：网关不经 utils、按坐标直接依赖 com:fleet-resilience，组合构建要换成 utils 的子项目（CI 里没有私服可拉）。"""
        self.create_builds()
        (self.root / "gateway/src/main/java/fixture/GatewayBreaker.java").write_text(
            "package fixture; public class GatewayBreaker { FleetResilience resilience; }\n")
        with (self.root / "gateway/build.gradle").open("a") as stream:
            stream.write("""
dependencies {
    implementation 'com:fleet-resilience:999.0'
}
tasks.register('assertResilienceWorkspace') {
    doLast {
        def dependency = configurations.compileClasspath.incoming.resolutionResult.allDependencies
                .find { it.requested.displayName == 'com:fleet-resilience:999.0' }
        assert dependency.selected.id instanceof org.gradle.api.artifacts.component.ProjectComponentIdentifier
        assert dependency.selected.id.projectPath == ':fleet-resilience'
        println 'VERIFIED fleet-resilience source subproject'
    }
}
""")
        result = self.gradle(':gateway:compileJava', ':gateway:assertResilienceWorkspace')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('VERIFIED fleet-resilience source subproject', result.stdout)
        self.assertTrue((self.root / 'utils/fleet-resilience/build/classes/java/main/fixture/FleetResilience.class').is_file())

    def test_traffic_canary_uses_utils_subproject_without_maven_local(self):
        self.create_builds()
        (self.root / "gateway/src/main/java/fixture/GatewayCanary.java").write_text("package fixture; public class GatewayCanary { CanaryRouting routing; }\n")
        with (self.root / "gateway/build.gradle").open("a") as stream:
            stream.write("""
dependencies {
    implementation 'com:traffic-canary:999.0'
}
tasks.register('assertCanaryWorkspace') {
    doLast {
        def dependency = configurations.compileClasspath.incoming.resolutionResult.allDependencies
                .find { it.requested.displayName == 'com:traffic-canary:999.0' }
        assert dependency.selected.id instanceof org.gradle.api.artifacts.component.ProjectComponentIdentifier
        assert dependency.selected.id.projectPath == ':traffic-canary'
        println 'VERIFIED traffic-canary source subproject'
    }
}
""")
        result = self.gradle(':gateway:compileJava', ':gateway:assertCanaryWorkspace')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('VERIFIED traffic-canary source subproject', result.stdout)
        self.assertTrue((self.root / 'utils/traffic-canary/build/classes/java/main/fixture/CanaryRouting.class').is_file())

    def test_symlinked_build_uses_target_working_directory(self):
        self.create_builds()
        original = self.root / "gateway"
        target = Path(self.temp.name) / "复用 service"
        original.rename(target)
        original.symlink_to(target, target_is_directory=True)
        with (self.root / 'build.gradle').open('a') as f:
            f.write("""
tasks.register('assertIncludedBuildIdentity') {
    doLast {
        def included = gradle.includedBuild('gateway')
        assert included.projectDir.absolutePath == included.projectDir.canonicalPath
        println 'VERIFIED included build uses physical path identity'
    }
}
""")
        result = self.gradle("-I", "scripts/verify-composite.gradle", "assertIncludedBuildIdentity", ":gateway:assertWorkspace", ":gateway:verifyCompositeModel")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("VERIFIED gateway:", result.stdout)
        self.assertIn('VERIFIED included build uses physical path identity', result.stdout)

    def test_idea_model_excludes_legacy_mobile_but_preserves_directory(self):
        self.create_builds()
        target = Path(self.temp.name) / '独立 mobile target'
        target.mkdir()
        marker = target / 'keep.txt'
        marker.write_bytes(b'independent mobile stays untouched\n')
        mobile = self.root / 'ai-wechat-mini-programs'
        mobile.symlink_to(target, target_is_directory=True)
        with (self.root / 'build.gradle').open('a') as f:
            f.write("""
tasks.register('assertIdeaScope') {
    doLast {
        def excluded = idea.module.excludeDirs
        def legacy = file('ai-wechat-mini-programs')
        assert excluded.contains(legacy)
        assert excluded.contains(legacy.canonicalFile)
        assert !excluded.contains(file('admin-web'))
        assert gradle.includedBuilds.size() == 11
        assert !gradle.includedBuilds.any { it.name == 'ai-wechat-mini-programs' }
    }
}
""")
        result = self.gradle('assertIdeaScope', 'ideaModule')
        self.assertEqual(result.returncode, 0, result.stdout)
        module = ET.parse(self.root / 'kellen-workspace.iml')
        excluded_urls = {item.get('url') for item in module.findall('.//excludeFolder')}
        excluded_paths = {Path(url.removeprefix('file://').replace('$MODULE_DIR$', str(self.root))).resolve()
                          for url in excluded_urls}
        self.assertIn(target.resolve(), excluded_paths)
        self.assertNotIn((self.root / 'admin-web').resolve(), excluded_paths)
        self.assertTrue(mobile.is_symlink())
        self.assertEqual(marker.read_bytes(), b'independent mobile stays untouched\n')

    def test_idea_model_preserves_active_web_when_legacy_mobile_aliases_it(self):
        self.create_builds()
        web = self.root / 'admin-web'
        web.mkdir()
        marker = web / 'keep.txt'
        marker.write_bytes(b'active web stays untouched\n')
        mobile = self.root / 'ai-wechat-mini-programs'
        mobile.symlink_to(web, target_is_directory=True)
        with (self.root / 'build.gradle').open('a') as f:
            f.write("""
tasks.register('assertActiveWebScope') {
    doLast {
        def web = file('admin-web').canonicalFile
        assert !idea.module.excludeDirs.any { it.canonicalFile == web }
        assert gradle.includedBuilds.size() == 11
    }
}
""")
        result = self.gradle('assertActiveWebScope', 'ideaModule')
        self.assertEqual(result.returncode, 0, result.stdout)
        module = ET.parse(self.root / 'kellen-workspace.iml')
        excluded = {Path(item.get('url').removeprefix('file://').replace('$MODULE_DIR$', str(self.root))).resolve()
                    for item in module.findall('.//excludeFolder')}
        self.assertNotIn(web.resolve(), excluded)
        self.assertTrue(mobile.is_symlink())
        self.assertEqual(marker.read_bytes(), b'active web stays untouched\n')


if __name__ == "__main__":
    unittest.main()
