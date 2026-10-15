# Validação de observabilidade do Summit Connect

Este procedimento valida o caminho Target API → OpenTelemetry Collector →
Prometheus de workloads do usuário → Thanos. Ele complementa `verify.sh` e
`ansible/verify.yml`: recursos existentes e endpoints saudáveis não provam
que os contadores chegaram ao armazenamento de métricas.

## Escopo e pré-requisitos

- Execute os comandos na raiz do repositório, com Python 3 e `oc` autenticado
  no cluster correto, com acesso de consulta ao Thanos e às Routes do lab.
- O lab precisa estar implantado, com realm `agents`, cliente
  `deployment-agent` e suas credenciais de demonstração configurados.
- O procedimento foi definido para **uma réplica da Target API protegida**.
  Ele não é um teste de balanceamento ou de observabilidade multirréplica.
- Execute uma medição por vez. Não rode outros agentes com o mesmo cliente
  durante o teste: os contadores não têm identificador de execução.
- As consultas geradas ficam restritas ao namespace do lab, ao serviço
  `target-api` e ao cliente `deployment-agent`. `AGENT_NAMESPACE` permite
  selecionar outro namespace da Target API; o padrão é `agent-demo`.
- Os scripts atuais permitem os certificados de laboratório sem validar a
  cadeia TLS. Essa configuração não é recomendação de segurança para produção.

## Sequência de execução

Confirme o contexto e aguarde o rollout, sem reiniciar nem remover recursos:

```bash
oc config current-context
oc whoami
oc -n "${AGENT_NAMESPACE:-agent-demo}" rollout status deployment/target-api-secured --timeout=180s
```

Não prossiga se o contexto não for o ambiente desejado ou se o rollout falhar.
Em seguida:

```bash
bash scripts/verify.sh
python3 scripts/verify_metrics.py
```

Execute o segundo comando somente se as verificações de recursos passarem.
O verificador de métricas descobre os endpoints pelo cluster, consulta um
snapshot inicial e verifica estas três séries separadamente:

| Métrica | Decisão | Ação |
|---|---|---|
| `agent_auth_requests_total` | `authorized` | `GET /api/deployments` |
| `agent_auth_requests_total` | `denied` | `GET /api/secrets` |
| `agent_scope_violations_total` | Sem esse rótulo | `GET /api/secrets` |

Se alguma série estiver ausente, ele gera tráfego de aquecimento e coleta
outro baseline. Só depois gera o tráfego medido e aguarda a atualização de
**todas** as séries. O aquecimento não conta como incremento da medição.

## Critérios de aceitação

O modo padrão retorna `0` e imprime `PASS` somente quando:

1. Todas as séries esperadas têm baseline próprio.
2. Há exatamente uma instância exportadora identificada.
3. Nenhuma série consultada perde `service_instance_id`, incluindo no
   baseline após o aquecimento e nos snapshots intermediários.
4. A instância permanece a mesma em todos os snapshots da medição.
5. O agente conclui o cenário com sucesso e cada contador esperado cresce.

Falhas retornam código diferente de zero. Um baseline vazio não significa
contador zero; uma série que aparece pela primeira vez não comprova
incremento. A ferramenta não soma instâncias para preencher lacunas.

Para repetir a aceitação, aguarde o término da primeira execução e rode
novamente `python3 scripts/verify_metrics.py`. Cada execução estabelece seu
próprio baseline. Não é necessário limpar o Prometheus, reiniciar pods ou
apagar dados para obter deltas válidos.

## Diagnóstico de falhas

| Mensagem ou condição | Como investigar |
|---|---|
| Mais de uma instância exportadora | Confira o rollout e aguarde as séries antigas expirarem. Não as some nem remova o rótulo de instância para obter aprovação. |
| Instância alterada durante a medição | Investigue reinício, rollout ou desaparecimento das séries. Depois da estabilização, faça uma nova execução completa. |
| Série sem `service_instance_id` | Confira a instrumentação e a preservação de atributos pelo Collector. A ausência é rejeitada mesmo se outras séries válidas estiverem presentes. |
| Baseline incompleto após aquecimento | Verifique os logs da Target API, o endpoint OTLP, a porta do ServiceMonitor e os seletores da consulta. |
| Contador sem incremento | Confira o resultado do agente e o caminho de exportação/coleta. Um gráfico com dados antigos não substitui essa verificação. |

O tempo de espera padrão é 150 segundos. Para um ambiente com coleta mais
lenta, pode-se aumentar explicitamente o orçamento, sem mudar os critérios:

```bash
python3 scripts/verify_metrics.py --wait 240
```

`--compare` é somente diagnóstico: **código zero nesse modo não aprova o
lab**. Ele não imprime `PASS` e não deve ser usado como gate de aceitação.

## Testes locais

Com Python 3 e PyYAML disponíveis, execute a suíte completa:

```bash
python3 -m unittest discover -s tests -v
```

Para executar somente as regressões rápidas de identidade e baseline:

```bash
python3 -m unittest discover -s tests -p test_verify_metrics.py -v
```

Esses testes mantêm o código de comparação real e controlam apenas as
respostas externas e o tempo de espera. A suíte mais ampla também exercita
o cliente contra servidores HTTP locais. Nenhuma dessas verificações
substitui a aceitação no cluster implantado.

## Limites do que foi demonstrado

O teste mostra o transporte e o incremento dos contadores esperados em
uma janela controlada. Não comprova correlação individual entre requisições
e métricas, retenção de auditoria, configuração de alertas ou renderização
da interface Perses. O dashboard deve ser conferido separadamente.

O MCP tem uma incompatibilidade de ferramentas já documentada no README;
o sucesso deste teste REST não resolve nem valida esse contrato. Também não
é certificação de suporte, conformidade regulatória ou prontidão para produção.
