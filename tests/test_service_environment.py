"""服务私有 OS 环境仅使用合成文件；不读取开发机 bindings 或真实凭据。"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import service_runtime_environment as service

class ServiceEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.path=self.root/'synthetic.json'
        self.values={'AI_STORAGE_KEK_B64':'synthetic-base64-value','AI_STORAGE_KEK_ID':'fixture-v1',
                     'AI_MODELCONTROLPLANE_APIKEY':'synthetic-catalog-value'}
        self.save(self.values)
    def save(self,value):
        self.path.write_text(json.dumps(value,ensure_ascii=False),encoding='utf-8');self.path.chmod(0o600)
    def test_valid_private_json_and_digest_never_expose_values(self):
        values,metadata=service.load_service_environment(self.path,'ai')
        self.assertEqual(values,self.values);self.assertEqual(metadata['sha256'],hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual(metadata['keys'],sorted(self.values));self.assertNotIn('synthetic-catalog-value',json.dumps(metadata))
    def test_mode_symlink_hardlink_owner_and_relative_paths_fail_closed(self):
        self.path.chmod(0o644)
        with self.assertRaises(service.EnvironmentError):service.load_service_environment(self.path,'ai')
        self.path.chmod(0o600);link=self.root/'link.json';link.symlink_to(self.path)
        with self.assertRaises(service.EnvironmentError):service.load_service_environment(link,'ai')
        hard=self.root/'hard.json';os.link(self.path,hard)
        with self.assertRaises(service.EnvironmentError):service.load_service_environment(self.path,'ai')
        hard.unlink()
        with patch.object(service.os,'getuid',return_value=os.getuid()+1):
            with self.assertRaises(service.EnvironmentError):service.load_service_environment(self.path,'ai')
        with self.assertRaises(service.EnvironmentError):service.load_service_environment(Path('relative.json'),'ai')
    def test_parent_symlink_and_digest_drift_fail_closed(self):
        directory=self.root/'linked';directory.symlink_to(self.root,target_is_directory=True)
        with self.assertRaises(service.EnvironmentError):service.load_service_environment(directory/self.path.name,'ai')
        _,metadata=service.load_service_environment(self.path,'ai');self.save({'AI_STORAGE_KEK_ID':'changed'})
        with self.assertRaises(service.EnvironmentError):service.load_service_environment(self.path,'ai',metadata['sha256'])
    def test_duplicate_unknown_empty_invalid_utf8_and_surrogates_are_rejected(self):
        for raw in [b'{"AI_STORAGE_KEK_ID":"one","AI_STORAGE_KEK_ID":"two"}',b'{}',b'[]',b'{"OTHER_KEY":"secret"}',
                    b'{"AI_STORAGE_KEK_ID":null}',b'{"AI_STORAGE_KEK_ID":true}',b'{"AI_STORAGE_KEK_ID":"\\u0000"}',
                    b'{"AI_STORAGE_KEK_ID":"\\ud800"}',b'\xff']:
            with self.subTest(kind=raw[:20]):
                self.path.write_bytes(raw)
                with self.assertRaises(service.EnvironmentError):service.load_service_environment(self.path,'ai')
    def test_gateway_receives_identity_keys(self):
        """服务身份第二期：网关出站 mTLS 与管理端口 HTTPS 也要本机身份（私有目录、信任包指纹、OpenBao 地址）。"""
        identity={'FLEET_SECURITY_IDENTITY_DIRECTORY':str(self.root/'identity'),
                  'FLEET_SECURITY_IDENTITY_BUNDLE_SHA256':'cd'*32,
                  'FLEET_SECURITY_IDENTITY_OPENBAO_URI':'https://openbao.github-dev.internal:8200'}
        self.assertTrue(service.IDENTITY_KEYS<=service.SERVICE_KEYS['gateway'])
        self.assertEqual(service.process_environment({},'gateway',identity)['FLEET_SECURITY_IDENTITY_BUNDLE_SHA256'],'cd'*32)

    def test_identity_keys_allowed_for_every_service(self):
        identity={'FLEET_SECURITY_IDENTITY_DIRECTORY':str(self.root/'identity'),
                  'FLEET_SECURITY_IDENTITY_BUNDLE_SHA256':'ab'*32,
                  'FLEET_SECURITY_IDENTITY_OPENBAO_URI':'https://openbao.github-dev.internal:8200'}
        self.save(identity)
        for name in ['user','ai-agent','ai','ai-memory','rag','mcp','message','report','gateway']:
            with self.subTest(service=name):
                self.assertEqual(service.load_service_environment(self.path,name)[0],identity)
        self.save({**self.values,**identity})
        self.assertEqual(service.load_service_environment(self.path,'ai')[0],{**self.values,**identity})
        for key,bad in [('FLEET_SECURITY_IDENTITY_DIRECTORY','relative/identity'),
                        ('FLEET_SECURITY_IDENTITY_BUNDLE_SHA256','AB'*32),
                        ('FLEET_SECURITY_IDENTITY_BUNDLE_SHA256','ab'*31),
                        ('FLEET_SECURITY_IDENTITY_OPENBAO_URI','http://openbao.github-dev.internal:8200'),
                        ('FLEET_SECURITY_IDENTITY_OPENBAO_URI','https://')]:
            with self.subTest(key=key,bad=bad):
                self.save({**identity,key:bad})
                with self.assertRaises(service.EnvironmentError)as raised:service.load_service_environment(self.path,'user')
                self.assertEqual(raised.exception.reason_code,'SERVICE_ENV_VALUES_INVALID')
                with self.assertRaises(service.EnvironmentError):service.process_environment({},'user',{key:bad})
    def test_openbao_address_is_an_optional_override_for_every_service(self):
        """OpenBao 地址缺省由服务从 Nacos 的共享地址表读：私有 JSON 不写它照常装载，也不替它往进程环境里补变量；写了就原样传给进程、盖过 Nacos。"""
        openbao='FLEET_SECURITY_IDENTITY_OPENBAO_URI'
        identity={'FLEET_SECURITY_IDENTITY_DIRECTORY':str(self.root/'identity'),
                  'FLEET_SECURITY_IDENTITY_BUNDLE_SHA256':'ab'*32}
        for name in sorted(service.SERVICES):
            for expected in (identity,{**identity,openbao:'https://openbao.invalid:8200'}):
                with self.subTest(service=name,override=openbao in expected):
                    self.save(expected)
                    values,metadata=service.load_service_environment(self.path,name)
                    self.assertEqual(values,expected);self.assertEqual(metadata['keys'],sorted(expected))
                    self.assertEqual(service.process_environment({'PATH':'keep'},name,values),{'PATH':'keep',**expected})
        # 地址可以不写，两项信任根的格式核对不跟着放松；留空串不等于没写，三项都拒（要去掉地址就删整个键）。
        for key,bad in [('FLEET_SECURITY_IDENTITY_DIRECTORY','relative/identity'),('FLEET_SECURITY_IDENTITY_DIRECTORY',''),
                        ('FLEET_SECURITY_IDENTITY_BUNDLE_SHA256','AB'*32),('FLEET_SECURITY_IDENTITY_BUNDLE_SHA256',''),
                        (openbao,'')]:
            with self.subTest(key=key,bad=bad):
                self.save({**identity,key:bad})
                with self.assertRaises(service.EnvironmentError)as raised:service.load_service_environment(self.path,'user')
                self.assertEqual(raised.exception.reason_code,'SERVICE_ENV_VALUES_INVALID')
    def test_foreign_service_never_receives_ai_keys_and_only_known_model_consumers_allowed(self):
        key='AI_MODELCONTROLPLANE_VERIFICATIONFILE'
        value=str(self.root/'model-verification.json')
        self.save({key:value})
        self.assertEqual(service.load_service_environment(self.path,'ai')[0],{key:value})
        for payload in (self.values,{key:value}):
            self.save(payload)
            for name in ['gateway','user','ai-agent','rag','ai-memory','mcp','message','report']:
                with self.assertRaises(service.EnvironmentError):service.load_service_environment(self.path,name)
        self.save({'GITHUB_GOOGLE_API_KEY':'synthetic-agent-model'})
        service.load_service_environment(self.path,'ai-agent')
        with self.assertRaises(service.EnvironmentError):service.load_service_environment(self.path,'rag')
        self.save({'GITHUB_RAG_QWEN_API_KEY':'synthetic-embedding-key'});service.load_service_environment(self.path,'rag')
    def test_native_env_quoted_subset_preserves_unicode_hash_quote_and_backslash_but_rejects_expansion(self):
        text=service.native_env_contents({'AI_STORAGE_KEK_ID':"中文 # literal'\\n"})
        self.assertEqual(text,'AI_STORAGE_KEK_ID="中文 # literal\'\\n"\n')
        for value in ['two\nlines','nul\x00value','quoted"value','$NAME$','${NAME}','$PROJECT_DIR$',' leading',' ','\u00a0leading']:
            with self.assertRaises(service.EnvironmentError):service.native_env_contents({'AI_STORAGE_KEK_ID':value})
    def test_scope_filters_storage_and_models_without_changing_database_or_business_values(self):
        raw={'GITHUB_OPENROUTER_API_KEY':'unassigned-model','GITHUB_MINIO_SECRET_KEY':'storage','GITHUB_OSS_ACCESS_KEY_SECRET':'storage','GITHUB_GOOGLE_API_KEY':'google',
             'GITHUB_QWEN_API_KEY':'qwen','GITHUB_DEEPSEEK_API_KEY':'deepseek','GITHUB_RAG_QWEN_API_KEY':'embedding',
             'GITHUB_RAG_ENGINE_URL':'engine','GITHUB_POSTGRESQL_AI_PASSWORD':'database',
             'GITHUB_CUSTOM_SOURCE_URL':'business'}
        for name in service.SERVICES:
            scoped=service.github_environment(raw,name)
            self.assertNotIn('GITHUB_OPENROUTER_API_KEY',scoped);self.assertNotIn('GITHUB_MINIO_SECRET_KEY',scoped);self.assertNotIn('GITHUB_OSS_ACCESS_KEY_SECRET',scoped)
            self.assertEqual('GITHUB_GOOGLE_API_KEY'in scoped,name=='ai-agent')
            self.assertEqual('GITHUB_RAG_QWEN_API_KEY'in scoped,name=='rag')
            self.assertEqual('GITHUB_RAG_ENGINE_URL'in scoped,name=='rag')
            for key in ['GITHUB_POSTGRESQL_AI_PASSWORD','GITHUB_CUSTOM_SOURCE_URL']:self.assertEqual(scoped[key],raw[key])
    def test_retired_rag_engine_shared_key_is_not_an_accepted_rag_key(self):
        # 第5阶段 rag 调引擎改用 Keycloak 客户端凭证，共享密钥退役；rag 的覆盖键只剩引擎地址。
        with self.assertRaises(service.EnvironmentError):
            service.process_environment({},'rag',{'GITHUB_RAG_ENGINE_API_KEY':'retired'})
        self.assertEqual(service.process_environment({},'rag',{'GITHUB_RAG_ENGINE_URL':'http://engine.test'})['GITHUB_RAG_ENGINE_URL'],'http://engine.test')
    def test_keycloak_client_secrets_only_reach_their_service(self):
        owners={'GITHUB_KEYCLOAK_GATEWAY_CLIENT_SECRET':'gateway','GITHUB_KEYCLOAK_AI_CLIENT_SECRET':'ai',
                'GITHUB_KEYCLOAK_RAG_CLIENT_SECRET':'rag','GITHUB_KEYCLOAK_USER_ADMIN_CLIENT_SECRET':'user'}
        raw={key:'synthetic-'+owner for key,owner in owners.items()}
        for name in service.SERVICES:
            scoped=service.github_environment(raw,name)
            for key,owner in owners.items():self.assertEqual(key in scoped,name==owner,(key,name))
    def test_rocketmq_credentials_only_reach_user_and_message(self):
        raw={'GITHUB_ROCKETMQ_USER_ACCESS_KEY':'u-ak','GITHUB_ROCKETMQ_USER_SECRET_KEY':'u-sk',
             'GITHUB_ROCKETMQ_MESSAGE_ACCESS_KEY':'m-ak','GITHUB_ROCKETMQ_MESSAGE_SECRET_KEY':'m-sk',
             'GITHUB_ROCKETMQ_HOST':'synthetic-host','GITHUB_ROCKETMQ_PORT':'9876'}
        for name in service.SERVICES:
            scoped=service.github_environment(raw,name)
            self.assertEqual('GITHUB_ROCKETMQ_USER_ACCESS_KEY' in scoped and 'GITHUB_ROCKETMQ_USER_SECRET_KEY' in scoped,name=='user')
            self.assertEqual('GITHUB_ROCKETMQ_MESSAGE_ACCESS_KEY' in scoped and 'GITHUB_ROCKETMQ_MESSAGE_SECRET_KEY' in scoped,name=='message')
            self.assertEqual(scoped['GITHUB_ROCKETMQ_HOST'],'synthetic-host');self.assertEqual(scoped['GITHUB_ROCKETMQ_PORT'],'9876')
    def test_nacos_admin_credentials_reach_no_service(self):
        raw={'GITHUB_NACOS_ADMIN_USERNAME':'synthetic-admin','GITHUB_NACOS_ADMIN_PASSWORD':'synthetic-admin-pass',
             'GITHUB_NACOS_USERNAME':'synthetic-app','GITHUB_NACOS_PASSWORD':'synthetic-app-pass'}
        for name in service.SERVICES:
            scoped=service.github_environment(raw,name)
            self.assertNotIn('GITHUB_NACOS_ADMIN_USERNAME',scoped);self.assertNotIn('GITHUB_NACOS_ADMIN_PASSWORD',scoped)
            self.assertEqual(scoped['GITHUB_NACOS_USERNAME'],'synthetic-app');self.assertEqual(scoped['GITHUB_NACOS_PASSWORD'],'synthetic-app-pass')
    def test_keycloak_issuer_reaches_all_services(self):
        for name in service.SERVICES:
            self.assertEqual(service.github_environment({'GITHUB_KEYCLOAK_ISSUER_URI':'https://synthetic/realms/github-dev'},name),
                             {'GITHUB_KEYCLOAK_ISSUER_URI':'https://synthetic/realms/github-dev'})
    def test_runtime_environment_holds_only_values_nacos_leaves_to_the_process_environment(self):
        # 发布到 Nacos 时保留占位符的值（Keycloak 客户端密钥、模型 key）和登录 Nacos 用的服务账号，只能由进程环境提供；
        # 已渲染进 Nacos 的数据库、RocketMQ 与共享地址表里的地址（Keycloak 签发地址、模型入口地址等）不在此列。
        raw={'GITHUB_KEYCLOAK_ISSUER_URI':'https://synthetic/realms/github-dev',
             'GITHUB_KEYCLOAK_GATEWAY_CLIENT_SECRET':'gw','GITHUB_KEYCLOAK_AI_CLIENT_SECRET':'ai',
             'GITHUB_KEYCLOAK_RAG_CLIENT_SECRET':'rag','GITHUB_KEYCLOAK_USER_ADMIN_CLIENT_SECRET':'ua',
             'GITHUB_KEYCLOAK_UNDECLARED_CLIENT_SECRET':'undeclared',
             'GITHUB_NACOS_USERNAME':'synthetic-app','GITHUB_NACOS_PASSWORD':'synthetic-app-pass',
             'GITHUB_NACOS_ADMIN_USERNAME':'synthetic-admin','GITHUB_NACOS_ADMIN_PASSWORD':'synthetic-admin-pass',
             'GITHUB_POSTGRESQL_USER_PASSWORD':'rendered','GITHUB_ROCKETMQ_USER_SECRET_KEY':'rendered',
             'GITHUB_ACTUATOR_TOKEN':'properties-only',
             'GITHUB_GOOGLE_API_KEY':'google','GITHUB_DEEPSEEK_API_KEY':'deepseek','GITHUB_QWEN_API_KEY':'qwen',
             'GITHUB_RAG_QWEN_API_KEY':'rag-qwen','GITHUB_UNDECLARED_API_KEY':'undeclared',
             'GITHUB_QWEN_BASE_URL':'rendered','GITHUB_RAG_ENGINE_URL':'rendered'}
        common={'GITHUB_NACOS_USERNAME','GITHUB_NACOS_PASSWORD'}
        own={'gateway':{'GITHUB_KEYCLOAK_GATEWAY_CLIENT_SECRET'},'ai':{'GITHUB_KEYCLOAK_AI_CLIENT_SECRET'},
             'rag':{'GITHUB_KEYCLOAK_RAG_CLIENT_SECRET','GITHUB_RAG_QWEN_API_KEY'},
             'user':{'GITHUB_KEYCLOAK_USER_ADMIN_CLIENT_SECRET'},
             'ai-agent':{'GITHUB_GOOGLE_API_KEY','GITHUB_DEEPSEEK_API_KEY','GITHUB_QWEN_API_KEY'}}
        for name in sorted(service.SERVICES):
            values=service.runtime_environment(raw,name)
            self.assertEqual(set(values),common|own.get(name,set()),name)
            self.assertEqual(values,{key:raw[key]for key in values})
    def test_process_environment_uses_real_child_environment_without_secret_arguments(self):
        source={'PATH':os.defpath,'AI_STORAGE_KEK_B64':'inherited-old','AI_MODELCONTROLPLANE_APIKEY':'inherited-old',
                'GITHUB_MINIO_SECRET_KEY':'inherited-storage','BUSINESS_OPTION':'keep'}
        env=service.process_environment(source,'ai',self.values)
        command=[sys.executable,'-c',"import os; assert __import__('hashlib').sha256(os.environ['AI_STORAGE_KEK_ID'].encode()).hexdigest()=='fc1c0e0c7ae8690bf702ade724d2543f81603a03b3956338f76ddef54ad713b9'; assert 'GITHUB_MINIO_SECRET_KEY' not in os.environ; print('CHILD_SCOPE_OK')"]
        result=subprocess.run(command,env=env,capture_output=True,text=True,timeout=5)
        self.assertEqual(result.returncode,0);self.assertEqual(result.stdout.strip(),'CHILD_SCOPE_OK')
        for name in service.SERVICES:
            if name!='ai':self.assertFalse(any(k.startswith(('AI_STORAGE_','AI_MODELCONTROLPLANE_'))for k in service.process_environment(source,name,{})))
        self.assertFalse(any(v in ' '.join(command)+result.stdout+result.stderr for v in self.values.values()))

if __name__=='__main__':unittest.main()
