#!/usr/bin/env python3
"""Gerador determinístico de dataset (75 documentos) e embeddings semânticos para a PoC de Busca (Lab 6).

Modela os campos reais do Paperless-ngx (`src/documents/search/_fields.py` e `_schema.py`)
acrescidos de um vetor denso de 64 dimensões (`embedding`) para avaliação comparativa entre:
  1. PostgreSQL 16 + pgvector (GIN tsvector + HNSW vector_cosine_ops)
  2. Elasticsearch 8.15 (BM25 multi_match + HNSW dense_vector cosine)
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from typing import Any

EMBEDDING_DIM = 64

# 16 eixos conceituais latentes (dimensões 0..15) + 48 dimensões de projeção léxico-morfológica (16..63)
SEMANTIC_AXES: list[tuple[str, dict[str, float]]] = [
    (
        "energia_eletrica",
        {
            "energia": 1.0, "eletrica": 1.0, "eletricidade": 1.0, "kwh": 1.2,
            "luz": 1.0, "iluminacao": 0.9, "tarifa": 0.8, "bandeira": 0.8,
            "enel": 1.1, "concessionaria": 0.7, "tensao": 0.8, "medidor": 0.8,
            "utilidades": 0.8, "residencial": 0.6, "consumo": 0.7, "despesa": 0.6,
            "despesas": 0.6, "conta": 0.6, "subestacao": 0.9, "transformador": 0.9,
        },
    ),
    (
        "saneamento_agua",
        {
            "agua": 1.1, "esgoto": 1.1, "saneamento": 1.1, "sabesp": 1.2,
            "hidrometro": 1.1, "hidrico": 1.0, "abastecimento": 0.9, "m3": 1.0,
            "litros": 0.8, "vazamento": 0.9, "tratamento": 0.6, "utilidades": 0.7,
            "conta": 0.5, "consumo": 0.6, "potavel": 1.0,
        },
    ),
    (
        "tributario_fiscal",
        {
            "imposto": 1.1, "impostos": 1.1, "tributo": 1.1, "tributos": 1.1,
            "darf": 1.2, "receita": 1.0, "federal": 0.9, "irpf": 1.2, "icms": 1.1,
            "iss": 1.0, "fazenda": 1.0, "aliquota": 1.0, "arrecadacao": 1.0,
            "contribuinte": 1.0, "fiscal": 0.9, "certidao": 0.8, "negativa": 0.8,
            "debito": 0.7, "declaracao": 0.8, "sefaz": 1.1,
        },
    ),
    (
        "faturamento_comercial",
        {
            "nota": 0.9, "fiscal": 0.8, "nfe": 1.2, "danfe": 1.2, "fatura": 1.0,
            "faturamento": 1.0, "comercial": 0.8, "fornecedor": 0.9, "mercadoria": 0.9,
            "servico": 0.7, "servicos": 0.7, "cobranca": 0.9, "emissao": 0.7,
            "cnpj": 0.8, "tomador": 0.9, "prestador": 0.9,
        },
    ),
    (
        "saude_diagnostico",
        {
            "saude": 1.0, "medico": 1.1, "medica": 1.1, "hospital": 1.1,
            "clinico": 1.0, "clinica": 1.0, "exame": 1.1, "exames": 1.1,
            "laudo": 1.0, "laboratorio": 1.1, "sangue": 1.0, "hemograma": 1.2,
            "ressonancia": 1.2, "cardiologia": 1.1, "paciente": 1.1, "diagnostico": 1.1,
            "fleury": 1.1, "sirio": 1.1, "prontuario": 1.1, "consulta": 0.8,
        },
    ),
    (
        "farmacia_terapia",
        {
            "medicamento": 1.2, "medicamentos": 1.2, "remedio": 1.1, "farmacia": 1.1,
            "prescricao": 1.2, "receituario": 1.2, "posologia": 1.2, "terapia": 1.0,
            "tratamento": 1.0, "comprimido": 1.0, "dosagem": 1.1, "antibiotico": 1.1,
        },
    ),
    (
        "juridico_contratos",
        {
            "contrato": 1.1, "contratual": 1.1, "clausula": 1.1, "clausulas": 1.1,
            "juridico": 1.1, "advocacia": 1.1, "obrigacoes": 1.0, "foro": 1.0,
            "vigencia": 1.0, "aditivo": 1.1, "assinatura": 0.8, "multa": 0.9,
            "penalidade": 0.9, "partes": 0.8, "confidencialidade": 1.0, "nda": 1.1,
        },
    ),
    (
        "trabalhista_rh",
        {
            "trabalhista": 1.2, "trabalho": 1.0, "empregado": 1.1, "colaborador": 1.0,
            "funcionario": 1.0, "holerite": 1.2, "folha": 1.0, "salario": 1.1,
            "remuneracao": 1.1, "ferias": 1.1, "fgts": 1.2, "inss": 1.1,
            "rescisao": 1.2, "demissao": 1.2, "desligamento": 1.2, "aviso": 1.0,
            "previo": 1.0, "clt": 1.2, "vinculo": 1.1, "empregaticio": 1.2,
        },
    ),
    (
        "imobiliario_condominio",
        {
            "imovel": 1.1, "imobiliario": 1.1, "imobiliaria": 1.1, "locacao": 1.2,
            "aluguel": 1.2, "condominio": 1.2, "condominial": 1.2, "iptu": 1.2,
            "inquilino": 1.1, "locatario": 1.1, "locador": 1.1, "vistoria": 1.0,
            "apartamento": 1.0, "sindico": 1.0, "assembleia": 0.9,
        },
    ),
    (
        "bancario_pagamentos",
        {
            "banco": 1.1, "bancario": 1.1, "pix": 1.2, "ted": 1.1, "boleto": 1.1,
            "comprovante": 1.0, "transferencia": 1.0, "extrato": 1.1, "liquidacao": 1.0,
            "itau": 1.1, "bradesco": 1.1, "agencia": 0.9, "conta": 0.7,
            "pagamento": 0.9, "quitacao": 1.0, "financeiro": 0.9,
        },
    ),
    (
        "engenharia_software_busca",
        {
            "software": 1.1, "arquitetura": 1.1, "microsservicos": 1.2, "microsservico": 1.2,
            "ocr": 1.1, "tesseract": 1.2, "tantivy": 1.2, "pgvector": 1.2,
            "elasticsearch": 1.2, "busca": 1.0, "semantica": 1.1, "vetorial": 1.1,
            "docker": 1.1, "container": 1.0, "api": 1.0, "openapi": 1.1,
            "cap": 1.1, "consistencia": 1.1, "eventual": 1.1, "paperless": 1.1,
        },
    ),
    (
        "seguranca_lgpd_iam",
        {
            "seguranca": 1.1, "lgpd": 1.2, "privacidade": 1.2, "auditoria": 1.1,
            "rbac": 1.2, "permissao": 1.0, "permissoes": 1.0, "acesso": 0.9,
            "criptografia": 1.1, "dados": 0.8, "pessoais": 0.9, "compliance": 1.1,
            "conformidade": 1.0, "vulnerabilidade": 1.1, "incidente": 1.0,
        },
    ),
    (
        "seguros_apolices",
        {
            "seguro": 1.2, "seguros": 1.2, "apolice": 1.2, "sinistro": 1.2,
            "cobertura": 1.1, "indenizacao": 1.2, "premio": 1.0, "seguradora": 1.2,
            "franquia": 1.1, " patrimonial": 1.0, "vida": 0.7, "endosso": 1.1,
        },
    ),
    (
        "educacao_academico",
        {
            "universidade": 1.2, "academico": 1.1, "diploma": 1.2, "certificado": 1.1,
            "certificacao": 1.1, "historico": 1.0, "escolar": 1.1, "curso": 1.0,
            "treinamento": 1.0, "capacitacao": 1.0, "matricula": 1.1, "jala": 1.2,
        },
    ),
    (
        "logistica_transporte",
        {
            "logistica": 1.2, "transporte": 1.1, "frete": 1.2, "cte": 1.2,
            "carga": 1.1, "entrega": 1.0, "remessa": 1.1, "transportadora": 1.2,
            "rastreamento": 1.0, "embarque": 1.1, "rodoviario": 1.1,
        },
    ),
    (
        "manutencao_engenharia_civil",
        {
            "manutencao": 1.1, "predial": 1.1, "engenharia": 1.0, "civil": 1.0,
            "reforma": 1.1, "inspecao": 1.1, "art": 1.2, "crea": 1.2,
            "laudo": 0.9, "estrutural": 1.1, "elevador": 1.1, "gerador": 1.1,
            "preventiva": 1.0, "corretiva": 1.0,
        },
    ),
]


def normalize_tokens(text: str) -> list[str]:
    """Normaliza texto removendo acentos, convertendo para minúsculas e extraindo tokens."""
    normalized = unicodedata.normalize("NFKD", text.lower())
    ascii_text = "".join(c for c in normalized if not unicodedata.combining(c))
    return re.findall(r"[a-z0-9]+", ascii_text)


def embed_text(text: str) -> list[float]:
    """Gera um vetor semântico determinístico normalizado (L2 = 1.0) de 64 dimensões.

    - Dimensões 0..15: ativação dos 16 eixos conceituais semânticos (com suporte a radicais/prefixos).
    - Dimensões 16..63: projeção determinística de radicais (5 chars) e bigramas conceituais.
    """
    tokens = normalize_tokens(text)
    vec = [0.0] * EMBEDDING_DIM

    # 1. Ativação dos 16 eixos conceituais semânticos (dims 0..15)
    for axis_idx, (_, weights) in enumerate(SEMANTIC_AXES):
        score = 0.0
        for tok in tokens:
            if tok in weights:
                score += weights[tok]
            else:
                # Match por prefixo/radical para capturar variações morfológicas
                for kw, w in weights.items():
                    if len(kw) >= 5 and len(tok) >= 5 and tok[:5] == kw[:5]:
                        score += w * 0.85
                        break
        vec[axis_idx] = score * 2.5

    # 2. Projeção de radicais nas dimensões 16..63 (peso menor para preservar dominância semântica)
    for tok in tokens:
        if len(tok) <= 2:
            continue
        stem = tok[:5]
        digest = hashlib.blake2b(stem.encode("utf-8"), digest_size=8).digest()
        idx = 16 + (digest[0] % (EMBEDDING_DIM - 16))
        sign = 1.0 if (digest[1] % 2 == 0) else -1.0
        vec[idx] += sign * 0.18

    # Normalização L2 para cálculo exato de similaridade de cosseno
    norm = math.sqrt(sum(x * x for x in vec))
    if norm < 1e-9:
        vec[0] = 1.0
        return vec
    return [round(x / norm, 6) for x in vec]


def _build_raw_templates() -> list[dict[str, Any]]:
    """Define 75 documentos realistas distribuídos em 15 grupos temáticos (5 documentos por grupo)."""
    groups: list[dict[str, Any]] = [
        # Grupo 1: Energia Elétrica (IDs 1..5)
        {
            "category": "energia_eletrica",
            "correspondent": "Enel Distribuição SP",
            "document_type": "Fatura",
            "storage_path": "financeiro/utilidades",
            "tags": ["energia", "utilidades", "mensal"],
            "docs": [
                (
                    "Fatura de Fornecimento Elétrico — Unidade Matriz Janeiro/2026",
                    "Demonstrativo mensal de consumo em kWh na rede de média tensão da concessionária Enel. "
                    "Leitura do medidor apontou 1.420 kWh com incidência de bandeira tarifária amarela e encargos de iluminação pública.",
                    "Conferido pelo setor administrativo; consumo dentro da média histórica.",
                ),
                (
                    "Demonstrativo de Tarifa de Alta Tensão — Subestação Industrial Fevereiro/2026",
                    "Faturamento de demanda contratada em kWh para alimentação dos servidores e refrigeração do data center. "
                    "Tensão nominal estabilizada pela concessionária Enel sem registro de quedas de fornecimento.",
                    "Bandeira verde aplicada no período.",
                ),
                (
                    "Aviso de Reajuste Tarifário e Consumo em kWh — Março/2026",
                    "Comunicado oficial da concessionária Enel sobre atualização da tarifa homologada pela ANEEL. "
                    "Medidor digital registrou consumo acumulado de 980 kWh com adicional de bandeira vermelha patamar 1.",
                    "Programado para débito automático no centro de custo operacional.",
                ),
                (
                    "Fatura Mensal de Iluminação e Rede Elétrica — Filial Campinas Abril/2026",
                    "Cobrança pelo suprimento energético de 640 kWh referente ao escritório regional. "
                    "Inclui tributos estaduais sobre tarifa da Enel e taxa municipal de iluminação.",
                    "Documento arquivado após conciliação financeira.",
                ),
                (
                    "Relatório de Eficiência Energética e Medição de Transformador — Maio/2026",
                    "Análise técnica do consumo em kWh nos quadros de distribuição e nobreaks. "
                    "A substituição das luminárias reduziu a demanda cobrada pela Enel em 18% no trimestre.",
                    "Auditoria interna de sustentabilidade e redução de custos fixos.",
                ),
            ],
        },
        # Grupo 2: Saneamento e Água (IDs 6..10)
        {
            "category": "saneamento_agua",
            "correspondent": "Sabesp Saneamento Básico",
            "document_type": "Fatura",
            "storage_path": "financeiro/utilidades",
            "tags": ["agua", "saneamento", "utilidades"],
            "docs": [
                (
                    "Conta de Abastecimento Hídrico e Coleta de Esgoto — Janeiro/2026",
                    "Fatura emitida pela Sabesp referente ao consumo de 42 m3 aferido no hidrômetro principal. "
                    "Serviços de fornecimento de água potável e tratamento de efluentes sanitários inclusos.",
                    "Consumo normal sem indícios de vazamento.",
                ),
                (
                    "Demonstrativo de Leitura de Hidrômetro — Sede Corporativa Fevereiro/2026",
                    "Medição mensal da Sabesp contabilizando 38 m3 de recursos hídricos utilizados. "
                    "Qualidade da água potável atende integralmente aos parâmetros físico-químicos vigentes.",
                    "Quitado via convênio bancário.",
                ),
                (
                    "Laudo de Inspeção de Rede Hidráulica e Hidrômetro — Março/2026",
                    "Vistoria técnica conjunta com a Sabesp para aferição de pressão e estanqueidade das tubulações. "
                    "Descartada hipótese de vazamento oculto após estabilização da leitura em 35 m3.",
                    "Anexado ao histórico predial.",
                ),
                (
                    "Fatura de Saneamento Básico e Efluentes — Abril/2026",
                    "Cobrança tarifária da Sabesp pelo abastecimento de água potável (40 m3) e coleta de esgoto comercial. "
                    "Tarifa progressiva aplicada conforme faixa de consumo corporativo.",
                    "Validado pelo gestor de facilities.",
                ),
                (
                    "Certificado de Potabilidade e Análise Hídrica Semestral — Maio/2026",
                    "Relatório laboratorial homologado junto à rede da Sabesp atestando pureza microbiológica nos reservatórios. "
                    "Consumo médio estabilizado em 36 m3 por ciclo de leitura do hidrômetro.",
                    "Obrigatório para renovação de alvará sanitário.",
                ),
            ],
        },
        # Grupo 3: Tributário e Fiscal (IDs 11..15)
        {
            "category": "tributario_fiscal",
            "correspondent": "Receita Federal do Brasil",
            "document_type": "Certidão",
            "storage_path": "juridico/tributario",
            "tags": ["impostos", "fiscal", "tributos"],
            "docs": [
                (
                    "Guia DARF de Recolhimento de Tributos Federais — Competência 01/2026",
                    "Documento de arrecadação de receitas federais referente ao IRPJ e CSLL apurados no trimestre. "
                    "Alíquota calculada sobre o lucro presumido conforme regulamentação da Receita Federal.",
                    "Recolhimento efetuado dentro do vencimento legal.",
                ),
                (
                    "Certidão Negativa de Débitos Relativos a Créditos Tributários Federais",
                    "A Receita Federal do Brasil e a Procuradoria-Geral da Fazenda Nacional certificam que não constam pendências "
                    "ou inscrições em dívida ativa em nome do contribuinte pesquisado.",
                    "Válida por 180 dias para participação em licitações.",
                ),
                (
                    "Comprovante de Transmissão de Declaração Fiscal DCTFWeb — Fevereiro/2026",
                    "Recibo de entrega da escrituração fiscal digital contendo apuração de contribuições previdenciárias e tributos. "
                    "Processado com sucesso nos sistemas da Receita Federal e SEFAZ.",
                    "Protocolo arquivado para auditoria contábil.",
                ),
                (
                    "Guia de Arrecadação Estadual ICMS e DIFAL — SEFAZ Março/2026",
                    "Apuração mensal do imposto sobre circulação de mercadorias com diferencial de alíquota interestadual. "
                    "Documento fiscal validado pela Secretaria da Fazenda sem divergências.",
                    "Conferido pela contabilidade externa.",
                ),
                (
                    "Relatório de Auditoria Tributária e Retenções na Fonte — Abril/2026",
                    "Revisão analítica das alíquotas de ISS, PIS, COFINS e IRRF retidos nas notas fiscais do semestre. "
                    "Conformidade integral perante as normas da Receita Federal e fisco municipal.",
                    "Aprovado pelo comitê fiscal.",
                ),
            ],
        },
        # Grupo 4: Faturamento Comercial / Notas Fiscais (IDs 16..20)
        {
            "category": "faturamento_comercial",
            "correspondent": "TechCorp Cloud Ltda",
            "document_type": "Nota Fiscal",
            "storage_path": "financeiro/notas-fiscais",
            "tags": ["nfe", "fornecedor", "cloud"],
            "docs": [
                (
                    "DANFE NF-e 0004821 — Licenciamento e Hospedagem em Nuvem Janeiro/2026",
                    "Nota fiscal eletrônica de prestação de serviços de infraestrutura cloud, armazenamento S3 e instâncias gerenciadas. "
                    "Emitida pelo fornecedor TechCorp Cloud Ltda com retenção de ISS na fonte.",
                    "Centro de custo: Engenharia de Plataforma.",
                ),
                (
                    "Nota Fiscal de Serviços Eletrônica NFS-e 0004910 — Consultoria DevOps Fevereiro/2026",
                    "Faturamento comercial referente a 120 horas de suporte especializado em automação de pipelines CI/CD e Kubernetes. "
                    "Prestador: TechCorp Cloud Ltda; tomador: Paperless Modernizado S.A.",
                    "Medição de horas aprovada pelo Tech Lead.",
                ),
                (
                    "DANFE NF-e 0005102 — Aquisição de Servidores e Switches de Rede Março/2026",
                    "Documento auxiliar da nota fiscal eletrônica cobrindo fornecimento de hardware corporativo e equipamentos de rack. "
                    "Mercadoria entregue pelo fornecedor TechCorp Cloud Ltda com garantia de 36 meses.",
                    "Tombamento patrimonial concluído.",
                ),
                (
                    "Fatura Comercial Consolidada e NFS-e 0005288 — Links Dedicados Abril/2026",
                    "Cobrança mensal de conectividade redundante, trânsito IP e proteção anti-DDoS fornecidos pela TechCorp Cloud Ltda. "
                    "Emissão fiscal em conformidade com o contrato de nível de serviço (SLA 99,95%).",
                    "SLA cumprido integralmente no mês.",
                ),
                (
                    "Nota Fiscal Eletrônica NFS-e 0005401 — Renovação de Certificados Digitais Maio/2026",
                    "Emissão comercial referente à assinatura de certificados TLS multi-domínio e carimbo de tempo ICP-Brasil. "
                    "Fornecedor TechCorp Cloud Ltda com liquidação programada para 30 dias.",
                    "Renovação anual obrigatória.",
                ),
            ],
        },
        # Grupo 5: Saúde e Diagnóstico Clínico (IDs 21..25)
        {
            "category": "saude_diagnostico",
            "correspondent": "Hospital Sírio-Libanês",
            "document_type": "Laudo Médico",
            "storage_path": "saude/exames",
            "tags": ["saude", "exame", "ocupacional"],
            "docs": [
                (
                    "Laudo de Exame Laboratorial — Hemograma Completo e Perfil Lipídico",
                    "Resultados analíticos processados pelo laboratório clínico do Hospital Sírio-Libanês. "
                    "Amostra de sangue venoso apresentou séries vermelha, branca e plaquetária dentro dos valores de referência para o paciente.",
                    "Check-up anual periódico.",
                ),
                (
                    "Relatório de Diagnóstico por Imagem — Ressonância Magnética da Coluna Lombar",
                    "Exame radiológico realizado no centro de diagnóstico do Hospital Sírio-Libanês. "
                    "Estruturas ósseas preservadas e ausência de compressões radiculares agudas segundo avaliação médica.",
                    "Arquivado no prontuário de saúde ocupacional.",
                ),
                (
                    "Avaliação Clínica de Cardiologia — Eletrocardiograma e Teste Ergométrico",
                    "Laudo médico cardiológico emitido após protocolo em esteira no Hospital Sírio-Libanês. "
                    "Resposta cronotrópica e pressórica fisiológica ao esforço, sem alterações isquêmicas no traçado.",
                    "Apto para atividades físicas e laborais.",
                ),
                (
                    "Atestado de Saúde Ocupacional (ASO) — Exame Periódico Anual 2026",
                    "Documento clínico assinado pelo médico coordenador do PCMSO após avaliação laboratorial e clínica. "
                    "Paciente considerado apto para a função de Engenheiro de Software sem restrições ergonômicas.",
                    "Cópia enviada ao departamento de RH.",
                ),
                (
                    "Laudo Laboratorial de Bioquímica Clínica — Glicemia e Função Hepática",
                    "Análise clínica automatizada de sangue realizada pelo laboratório conveniado ao Hospital Sírio-Libanês. "
                    "Índices metabólicos normais, recomendando-se acompanhamento médico preventivo anual.",
                    "Exame complementar do programa de qualidade de vida.",
                ),
            ],
        },
        # Grupo 6: Farmácia e Prescrição Terapêutica (IDs 26..30)
        {
            "category": "farmacia_terapia",
            "correspondent": "Laboratório Fleury & Drogaria SP",
            "document_type": "Laudo Médico",
            "storage_path": "saude/prescricoes",
            "tags": ["farmacia", "medicamento", "saude"],
            "docs": [
                (
                    "Prescrição Médica e Receituário de Controle Especial — Tratamento Clínico",
                    "Receituário emitido com posologia detalhada de medicamento anti-inflamatório e protetor gástrico. "
                    "Administração oral de 1 comprimido a cada 12 horas durante 7 dias conforme orientação terapêutica.",
                    "Reembolso solicitado ao plano de saúde.",
                ),
                (
                    "Cupom Fiscal Farmacêutico — Aquisição de Medicamentos Contínuos",
                    "Comprovante de dispensação em farmácia credenciada contendo antibiótico e analgésico sob prescrição. "
                    "Lote e validade conferidos pelo farmacêutico responsável conforme normas da ANVISA.",
                    "Anexado ao pedido de reembolso médico.",
                ),
                (
                    "Guia de Orientação Posológica e Terapia Medicamentosa Domiciliar",
                    "Protocolo farmacêutico detalhando horários de dosagem, interações medicamentosas e cuidados na conservação "
                    "dos remédios prescritos após alta ambulatorial.",
                    "Documento informativo ao paciente.",
                ),
                (
                    "Relatório de Reembolso de Despesas com Farmácia e Insumos Terapêuticos",
                    "Consolidação de notas e receituários médicos para ressarcimento de medicamentos adquiridos no trimestre. "
                    "Todos os itens possuem prescrição clínica vinculada e posologia registrada.",
                    "Reembolso integral aprovado pela operadora.",
                ),
                (
                    "Declaração de Dispensação de Medicamento Especializado de Alto Custo",
                    "Comprovante técnico de fornecimento farmacêutico para terapia contínua com controle de temperatura. "
                    "Dosagem ajustada conforme última avaliação clínica anexada ao processo.",
                    "Renovação trimestral de receituário.",
                ),
            ],
        },
        # Grupo 7: Jurídico e Contratos (IDs 31..35)
        {
            "category": "juridico_contratos",
            "correspondent": "Advocacia Mendes & Associados",
            "document_type": "Contrato",
            "storage_path": "juridico/contratos",
            "tags": ["contrato", "juridico", "compliance"],
            "docs": [
                (
                    "Contrato de Prestação de Serviços Tecnológicos e Cláusulas de SLA",
                    "Instrumento jurídico celebrado entre as partes estabelecendo obrigações contratuais, níveis de serviço, "
                    "penalidades por indisponibilidade, multa rescisória e eleição do foro da comarca de São Paulo.",
                    "Assinado digitalmente via ICP-Brasil; vigência de 24 meses.",
                ),
                (
                    "Acordo de Confidencialidade e Não Divulgação (NDA) — Parceiros Estratégicos",
                    "Termo jurídico vinculante elaborado por Advocacia Mendes & Associados protegendo segredos industriais, "
                    "código-fonte e arquitetura de software sob pena de multa contratual e reparação de danos.",
                    "Arquivado no repositório societário.",
                ),
                (
                    "Primeiro Termo Aditivo ao Contrato de Fornecimento de Licenças Corporativas",
                    "Aditivo contratual prorrogando o prazo de vigência por 12 meses adicionais e repactuando cláusulas "
                    "de reajuste financeiro pelo índice IPCA sem alteração das demais obrigações jurídicas.",
                    "Parecer favorável do departamento jurídico.",
                ),
                (
                    "Parecer Jurídico sobre Responsabilidade Civil e Cláusulas de Indenização",
                    "Análise técnica emitida pela banca Advocacia Mendes & Associados acerca dos limites de responsabilidade "
                    "contratual, caso fortuito e hipóteses de rescisão unilateral motivada.",
                    "Subsídio para negociação com grandes clientes.",
                ),
                (
                    "Distrato e Termo de Quitação Recíproca de Obrigações Contratuais",
                    "Instrumento jurídico formalizando o encerramento amigável da relação contratual entre as partes, "
                    "outorgando plena, rasa e irrevogável quitação sem incidência de multa ou penalidades pendentes.",
                    "Contrato encerrado e arquivado.",
                ),
            ],
        },
        # Grupo 8: Trabalhista e Recursos Humanos (IDs 36..40)
        {
            "category": "trabalhista_rh",
            "correspondent": "Diretoria de Recursos Humanos",
            "document_type": "Recibo Trabalhista",
            "storage_path": "rh/folha-pessoal",
            "tags": ["rh", "trabalhista", "folha"],
            "docs": [
                (
                    "Termo de Rescisão do Contrato de Trabalho (TRCT) e Aviso Prévio Indenizado",
                    "Documento oficial de desligamento de colaborador sob regime CLT, discriminando saldo de salário, "
                    "férias proporcionais, décimo terceiro, multa rescisória de 40% do FGTS e cumprimento de aviso prévio.",
                    "Homologado sem ressalvas; guias de FGTS e chave de conectividade entregues.",
                ),
                (
                    "Demonstrativo de Pagamento de Salário (Holerite) — Competência Março/2026",
                    "Folha de pagamento mensal do empregado detalhando remuneração base, adicional de horas extras, "
                    "descontos legais de INSS e IRRF, além do depósito mensal na conta vinculada do FGTS.",
                    "Assinatura eletrônica do colaborador confirmada.",
                ),
                (
                    "Aviso e Recibo de Concessão de Férias Regulamentares — Exercício 2025/2026",
                    "Notificação formal de gozo de 30 dias de férias nos termos da legislação trabalhista (CLT), "
                    "acrescida do terço constitucional pago antecipadamente na folha do colaborador.",
                    "Período aquisitivo regularizado no sistema de RH.",
                ),
                (
                    "Contrato Individual de Trabalho por Prazo Indeterminado e Acordo de Teletrabalho",
                    "Admissão de funcionário sob regime CLT com definição de jornada, remuneração mensal, benefícios "
                    "e aditivo regulamentando o vínculo empregatício em modalidade remota (home office).",
                    "Registro concluído no eSocial.",
                ),
                (
                    "Extrato Analítico de Recolhimento do FGTS e Contribuição Previdenciária INSS",
                    "Comprovante de regularidade trabalhista atestando os depósitos mensais do Fundo de Garantia "
                    "e repasses previdenciários de toda a folha de colaboradores da empresa.",
                    "Auditoria trabalhista trimestral.",
                ),
            ],
        },
        # Grupo 9: Imobiliário, Locação e Condomínio (IDs 41..45)
        {
            "category": "imobiliario_condominio",
            "correspondent": "Imobiliária Prime & Condomínio Berrini",
            "document_type": "Contrato",
            "storage_path": "imobiliario/locacao",
            "tags": ["imobiliario", "condominio", "aluguel"],
            "docs": [
                (
                    "Contrato de Locação Comercial de Conjunto Corporativo — Edifício Berrini",
                    "Instrumento de locação de imóvel não residencial firmado entre locador e locatário por 60 meses. "
                    "Estabelece valor mensal do aluguel, garantia locatícia e responsabilidade pelos encargos de IPTU e condomínio.",
                    "Imóvel sede do escritório de tecnologia.",
                ),
                (
                    "Boleto e Demonstrativo de Rateio de Cota Condominial — Março/2026",
                    "Prestação de contas do Condomínio Berrini aprovada pelo síndico em assembleia, discriminando despesas "
                    "ordinárias de portaria, limpeza, fundo de reserva e manutenção das áreas comuns do imóvel.",
                    "Cota condominial paga até o dia 10.",
                ),
                (
                    "Laudo de Vistoria Inicial de Imóvel Comercial para Locação",
                    "Relatório fotográfico e descritivo elaborado pela Imobiliária Prime registrando o estado de conservação "
                    "de pisos, pintura, esquadrias e instalações do apartamento/conjunto antes da entrada do inquilino.",
                    "Parte integrante do contrato de aluguel.",
                ),
                (
                    "Notificação de Lançamento e Quitação Anual de IPTU 2026 — Prefeitura Municipal",
                    "Carnê de imposto predial e territorial urbano referente ao imóvel comercial locado. "
                    "Pagamento em cota única pelo locatário com desconto municipal de 5%.",
                    "Comprovante enviado à Imobiliária Prime.",
                ),
                (
                    "Ata de Assembleia Geral Ordinária de Condomínio — Aprovação Orçamentária",
                    "Deliberação dos condôminos e proprietários sobre a previsão orçamentária anual, eleição de síndico "
                    "e obras de modernização da fachada do edifício comercial.",
                    "Registrada em cartório de títulos e documentos.",
                ),
            ],
        },
        # Grupo 10: Bancário e Pagamentos (IDs 46..50)
        {
            "category": "bancario_pagamentos",
            "correspondent": "Banco Itaú Unibanco S.A.",
            "document_type": "Comprovante Bancário",
            "storage_path": "financeiro/bancario",
            "tags": ["banco", "pix", "comprovante"],
            "docs": [
                (
                    "Comprovante de Transferência Instantânea PIX — Liquidação de Fornecedor",
                    "Recibo bancário emitido pelo Banco Itaú confirmando transferência PIX concluída com sucesso. "
                    "Contém código de autenticação E2E, agência, conta corrente de origem e quitação imediata da obrigação.",
                    "Conciliado automaticamente no ERP.",
                ),
                (
                    "Extrato Consolidado de Conta Corrente e Aplicações Financeiras — Março/2026",
                    "Movimentação bancária mensal do Banco Itaú apresentando créditos de clientes, liquidação de boletos, "
                    "transferências TED e rendimento líquido das aplicações de caixa em CDB DI.",
                    "Fechamento mensal de tesouraria.",
                ),
                (
                    "Comprovante de Liquidação de Boleto de Cobrança Registrada",
                    "Autenticação mecânica digital do Banco Itaú referente ao pagamento de título bancário no vencimento. "
                    "Código de barras validado sem incidência de juros ou encargos moratórios.",
                    "Anexado ao processo de contas a pagar.",
                ),
                (
                    "Aviso de Transferência Eletrônica Disponível (TED) — Remessa Corporativa",
                    "Ordem de transferência bancária interbancária processada na mesma data-valor pelo Banco Itaú. "
                    "Fundos creditados na conta do favorecido para quitação de adiantamento contratual.",
                    "Autorizado com dupla assinatura na tesouraria.",
                ),
                (
                    "Carta de Circularização e Confirmação de Saldos Bancários para Auditoria",
                    "Declaração oficial emitida pelo Banco Itaú confirmando saldos disponíveis em conta corrente, "
                    "aplicações financeiras e inexistência de operações de crédito em aberto no encerramento do trimestre.",
                    "Documento exigido pelos auditores independentes.",
                ),
            ],
        },
        # Grupo 11: Engenharia de Software e Busca Semântica (IDs 51..55)
        {
            "category": "engenharia_software_busca",
            "correspondent": "Equipe de Arquitetura Capstone",
            "document_type": "Relatório Técnico",
            "storage_path": "engenharia/arquitetura",
            "tags": ["arquitetura", "microsservicos", "busca"],
            "docs": [
                (
                    "ADR-006: Padrão Database-per-Service e Extração do Motor de Busca do Paperless-ngx",
                    "Decisão arquitetural substituindo o índice local Tantivy (sujeito a contenção de file locks em disco) "
                    "por um microsserviço de busca desacoplado com banco dedicado, combinando busca léxica e busca semântica vetorial.",
                    "Documento base da Fase 2 de modernização.",
                ),
                (
                    "Avaliação Comparativa: PostgreSQL + pgvector vs. Elasticsearch sob o Teorema CAP",
                    "Relatório de engenharia analisando os trade-offs entre consistência (CP) e disponibilidade (AP), "
                    "índices HNSW para embeddings vetoriais, custo de memória em containers Docker e consistência eventual via filas.",
                    "Referência técnica do Laboratório da Semana 6.",
                ),
                (
                    "Especificação OpenAPI 3.1.0 para o Microsserviço de Busca (/search e /suggest)",
                    "Definição API-first do serviço de busca na porta 8081 incluindo busca textual completa, similaridade semântica "
                    "por vetores densos, filtros por metadados RBAC, paginação estruturada e realce de sintaxe (highlighting).",
                    "Contrato revisado pelo time de plataforma.",
                ),
                (
                    "Relatório de Integração da Camada Anticorrupção (ACL) com Motor OCR Tesseract",
                    "Documentação técnica do pipeline assíncrono em containers Docker isolados, detalhando retries com backoff "
                    "exponencial, chaves de idempotência e envio de eventos de indexação após conclusão do OCR.",
                    "Entregável validado na revisão de meio de curso.",
                ),
                (
                    "Plano de Reconciliação de Índices e Consistência Eventual em Sistemas Distribuídos",
                    "Estratégia arquitetural para lidar com atrasos de propagação (replication/indexing lag), Dead Letter Queues (DLQ) "
                    "e jobs periódicos de reconciliação entre o banco relacional primário e o banco de busca especializado.",
                    "Padrão Single-Writer / Multi-Reader aplicado.",
                ),
            ],
        },
        # Grupo 12: Segurança da Informação, LGPD e IAM (IDs 56..60)
        {
            "category": "seguranca_lgpd_iam",
            "correspondent": "Comitê de Segurança e Privacidade (DPO)",
            "document_type": "Relatório Técnico",
            "storage_path": "engenharia/seguranca",
            "tags": ["seguranca", "lgpd", "rbac"],
            "docs": [
                (
                    "Relatório de Impacto à Proteção de Dados Pessoais (RIPD / LGPD) — Gestão Documental",
                    "Mapeamento do ciclo de vida de dados pessoais sensíveis extraídos via OCR, políticas de retenção, "
                    "anonimização e controles de privacidade em conformidade com a Lei Geral de Proteção de Dados (LGPD).",
                    "Aprovado pelo Encarregado de Dados (DPO).",
                ),
                (
                    "Matriz de Controle de Acesso Baseado em Papéis (RBAC) e Permissões de Busca",
                    "Especificação de segurança garantindo que consultas no microsserviço de busca apliquem filtros estritos "
                    "de owner_id e viewer_ids, impedindo vazamento de documentos restritos entre diferentes departamentos.",
                    "Auditoria de segurança IAM aprovada.",
                ),
                (
                    "Laudo de Teste de Intrusão (Pentest) e Análise de Vulnerabilidades de Containers",
                    "Avaliação de segurança ofensiva nas APIs REST e imagens Docker do ecossistema, verificando criptografia TLS, "
                    "validação de payloads, sanitização de queries de busca e ausência de credenciais expostas.",
                    "Zero vulnerabilidades críticas identificadas.",
                ),
                (
                    "Política de Criptografia em Repouso e em Trânsito para Armazenamento de Objetos S3",
                    "Norma corporativa exigindo cifragem AES-256 nos volumes de documentos e verificação de integridade "
                    "por hashes SHA-256 em todas as transferências entre o monólito e os microsserviços.",
                    "Conformidade ISO/IEC 27001.",
                ),
                (
                    "Plano de Resposta a Incidentes de Segurança e Trilha de Auditoria Imutável",
                    "Procedimento operacional padrão para detecção de acessos anômalos, rastreamento via correlation_id "
                    "em logs estruturados e contenção imediata de incidentes de segurança da informação.",
                    "Simulado semestralmente pela equipe de SRE.",
                ),
            ],
        },
        # Grupo 13: Seguros e Apólices Patrimoniais (IDs 61..65)
        {
            "category": "seguros_apolices",
            "correspondent": "Porto Seguro Cia de Seguros Gerais",
            "document_type": "Contrato",
            "storage_path": "juridico/seguros",
            "tags": ["seguro", "apolice", "patrimonial"],
            "docs": [
                (
                    "Apólice de Seguro Empresarial e Patrimonial — Cobertura contra Incêndio e Danos Elétricos",
                    "Contrato de seguro emitido pela seguradora detalhando limite máximo de indenização, valor do prêmio anual, "
                    "franquia dedutível e cobertura integral para equipamentos de TI e instalações do escritório.",
                    "Vigência anual renovada.",
                ),
                (
                    "Apólice de Seguro de Responsabilidade Civil Profissional e Riscos Cibernéticos",
                    "Cobertura securitária específica para empresas de tecnologia contra sinistros digitais, custos de resposta "
                    "a incidentes e eventuais reclamações de terceiros decorrentes de falhas de serviço.",
                    "Prêmio quitado em parcela única.",
                ),
                (
                    "Endosso de Inclusão de Novos Equipamentos na Apólice Patrimonial",
                    "Aditamento emitido pela seguradora atualizando a importância segurada após aquisição de novos servidores, "
                    "com ajuste proporcional do prêmio e manutenção das condições de franquia.",
                    "Vinculado à NF-e 0005102.",
                ),
                (
                    "Relatório de Regulação de Sinistro e Comprovante de Indenização Securitaria",
                    "Laudo de vistoria da seguradora aprovando o pagamento de indenização líquida (descontada a franquia) "
                    "referente a dano elétrico em equipamento de climatização coberto pela apólice vigente.",
                    "Indenização creditada em conta bancária.",
                ),
                (
                    "Certificado de Seguro de Vida em Grupo para Colaboradores",
                    "Estipulação de apólice coletiva garantindo cobertura de vida e invalidez para todos os funcionários "
                    "ativos da empresa, conforme exigência de convenção coletiva de trabalho.",
                    "Benefício corporativo gerido pelo RH.",
                ),
            ],
        },
        # Grupo 14: Educação, Certificações e Treinamento (IDs 66..70)
        {
            "category": "educacao_academico",
            "correspondent": "Jala University & Instituto de Certificação",
            "document_type": "Certidão",
            "storage_path": "rh/treinamentos",
            "tags": ["educacao", "certificacao", "academico"],
            "docs": [
                (
                    "Certificado de Conclusão — Especialização em Arquitetura de Sistemas Distribuídos",
                    "Certificação acadêmica emitida pela Jala University atestando aprovação com excelência nos módulos "
                    "de design de microsserviços, padrões de integração, teorema CAP e bancos de dados especializados.",
                    "Carga horária de 180 horas concluída.",
                ),
                (
                    "Histórico Acadêmico Oficial e Ementa de Engenharia de Software Comercial",
                    "Documento institucional emitido pela secretaria acadêmica detalhando disciplinas cursadas, notas de "
                    "laboratórios práticos, projetos Capstone e matrícula ativa do estudante.",
                    "Validado por código de autenticidade digital.",
                ),
                (
                    "Certificado Internacional de Proficiência em Cloud Architect & Kubernetes",
                    "Credencial técnica comprovando aprovação em exame prático de arquitetura em nuvem, orquestração de "
                    "containers, observabilidade e alta disponibilidade de serviços.",
                    "Reembolso de certificação aprovado pelo programa de capacitação.",
                ),
                (
                    "Comprovante de Matrícula e Cronograma de Treinamento Corporativo em IA e Busca Vetorial",
                    "Inscrição institucional de engenheiros no curso intensivo de recuperação de informação (RAG), "
                    "embeddings semânticos, índices HNSW e motores de busca híbrida.",
                    "Treinamento técnico do trimestre.",
                ),
                (
                    "Diploma de Graduação em Engenharia de Software — Registro Acadêmico",
                    "Título universitário conferido após conclusão integral da grade curricular e defesa do projeto "
                    "de modernização arquitetural de sistemas legados.",
                    "Cópia arquivada no dossiê funcional do colaborador.",
                ),
            ],
        },
        # Grupo 15: Logística, Transporte e Manutenção Predial (IDs 71..75)
        {
            "category": "logistica_transporte",
            "correspondent": "Expresso Logística & Engenharia Predial S.A.",
            "document_type": "Nota Fiscal",
            "storage_path": "operacoes/logistica-manutencao",
            "tags": ["logistica", "manutencao", "operacoes"],
            "docs": [
                (
                    "Conhecimento de Transporte Eletrônico (CT-e) — Frete de Equipamentos de Data Center",
                    "Documento fiscal de transporte rodoviário de cargas acobertando a remessa segura de racks e servidores "
                    "com seguro de carga, rastreamento satelital e entrega agendada na matriz.",
                    "Entrega concluída sem avarias.",
                ),
                (
                    "Nota Fiscal de Frete e Logística Reversa de Equipamentos Eletrônicos",
                    "Faturamento da transportadora referente à coleta, transporte e destinação ambientalmente adequada "
                    "de ativos de informática desativados, com emissão de manifesto de carga.",
                    "Vinculado à política de descarte sustentável.",
                ),
                (
                    "Laudo Técnico de Manutenção Preventiva de Geradores e Nobreaks (com ART/CREA)",
                    "Relatório de engenharia elétrica e manutenção predial atestando testes de carga nos geradores de emergência, "
                    "com Anotação de Responsabilidade Técnica (ART) registrada no CREA.",
                    "Manutenção preventiva trimestral concluída.",
                ),
                (
                    "Relatório de Inspeção Predial e Manutenção Corretiva de Elevadores",
                    "Ordem de serviço técnica detalhando substituição de componentes eletromecânicos, calibração de sensores "
                    "de segurança e aprovação na inspeção periódica obrigatória do edifício.",
                    "Equipamento liberado para operação normal.",
                ),
                (
                    "Laudo de Reforma Civil e Adequação Acústica das Salas de Reunião (ART/CREA)",
                    "Memorial descritivo de engenharia civil referente às obras de isolamento acústico, revisão de climatização "
                    "e conformidade estrutural das instalações corporativas.",
                    "Obra entregue e recebida pela administração.",
                ),
            ],
        },
    ]
    return groups


def generate_documents() -> list[dict[str, Any]]:
    """Constrói a lista completa de 75 documentos com metadados ricos e vetores de 64 dimensões."""
    groups = _build_raw_templates()
    documents: list[dict[str, Any]] = []
    base_date = date(2026, 1, 5)
    doc_id = 1

    for group_idx, group in enumerate(groups):
        for item_idx, (title, content, notes_text) in enumerate(group["docs"]):
            created_date = base_date + timedelta(days=(doc_id * 3) % 270)
            modified_dt = f"{created_date.isoformat()}T14:30:00Z"
            added_dt = f"{created_date.isoformat()}T09:15:00Z"
            owner_id = ((doc_id - 1) % 3) + 1
            viewer_ids = sorted(list({owner_id, ((doc_id) % 3) + 1}))
            page_count = ((doc_id * 3) % 18) + 1
            asn = 1000 + doc_id

            raw_hash = hashlib.sha256(f"{doc_id}:{title}:{content}".encode("utf-8")).hexdigest()
            full_text_for_embedding = f"{title}. {content} {group['correspondent']} {' '.join(group['tags'])}"
            embedding = embed_text(full_text_for_embedding)

            doc = {
                "id": doc_id,
                "title": title,
                "content": content,
                "correspondent": group["correspondent"],
                "document_type": group["document_type"],
                "storage_path": group["storage_path"],
                "original_filename": f"DOC-{doc_id:04d}_{group['category']}_{item_idx + 1}.pdf",
                "tags": group["tags"],
                "checksum": raw_hash,
                "asn": asn,
                "page_count": page_count,
                "created": created_date.isoformat(),
                "modified": modified_dt,
                "added": added_dt,
                "owner_id": owner_id,
                "viewer_ids": viewer_ids,
                "notes_text": notes_text,
                "semantic_category": group["category"],
                "embedding": embedding,
            }
            documents.append(doc)
            doc_id += 1

    return documents


# Consultas padronizadas de benchmark para testar exatamente os mesmos cenários nos dois bancos
BENCHMARK_QUERIES: dict[str, list[dict[str, Any]]] = {
    "full_text_queries": [
        {
            "id": "FTS-01",
            "description": "Busca textual simples por termos contábeis/fiscais (DARF + Receita Federal)",
            "query": "DARF Receita Federal tributos",
            "expected_category": "tributario_fiscal",
        },
        {
            "id": "FTS-02",
            "description": "Busca textual técnica por arquitetura de busca e problemas de lock no Tantivy",
            "query": "Tantivy file locks microsserviço busca",
            "expected_category": "engenharia_software_busca",
        },
        {
            "id": "FTS-03",
            "description": "Busca textual médica por exames laboratoriais e cardiologia",
            "query": "hemograma cardiologia Hospital Sírio-Libanês",
            "expected_category": "saude_diagnostico",
        },
    ],
    "filter_queries": [
        {
            "id": "FLT-01",
            "description": "Filtro combinado: Faturas de utilidades criadas a partir de 2026-01-01 para owner_id=1",
            "query": "consumo tarifa",
            "document_type": "Fatura",
            "created_from": "2026-01-01",
            "owner_id": 1,
        },
        {
            "id": "FLT-02",
            "description": "Filtro por tag ('juridico') e tipo documental ('Contrato')",
            "query": "obrigações cláusulas multa",
            "document_type": "Contrato",
            "tag": "juridico",
        },
        {
            "id": "FLT-03",
            "description": "Filtro por correspondente ('Banco Itaú Unibanco S.A.') e tipo ('Comprovante Bancário')",
            "query": "transferência quitação",
            "correspondent": "Banco Itaú Unibanco S.A.",
            "document_type": "Comprovante Bancário",
        },
    ],
    "semantic_queries": [
        {
            "id": "SEM-01",
            "description": "Consulta conceitual sobre gastos de eletricidade e conta de luz (sem usar 'Enel' ou 'Fatura')",
            "query": "despesas com conta de luz e eletricidade residencial",
            "lexical_note": "Note que palavras como 'luz' e 'eletricidade' não aparecem literalmente nos títulos das faturas da Enel (que usam 'kWh', 'Tensão', 'Fornecimento Elétrico')",
            "expected_category": "energia_eletrica",
        },
        {
            "id": "SEM-02",
            "description": "Consulta conceitual sobre demissão de funcionário e direitos na saída da empresa",
            "query": "demissão de empregado, acerto trabalhista e saída da empresa",
            "lexical_note": "Captura documentos sobre TRCT, rescisão contratual CLT, FGTS e aviso prévio por proximidade vetorial",
            "expected_category": "trabalhista_rh",
        },
        {
            "id": "SEM-03",
            "description": "Consulta conceitual sobre proteção de privacidade e controle de acesso a documentos confidenciais",
            "query": "proteção de dados pessoais, privacidade LGPD e bloqueio de acesso não autorizado",
            "lexical_note": "Recupera relatórios de impacto LGPD, matriz RBAC e políticas de criptografia",
            "expected_category": "seguranca_lgpd_iam",
        },
    ],
    "hybrid_queries": [
        {
            "id": "HYB-01",
            "description": "Busca Híbrida (RRF: Texto Completo + Vetorial Semântico + Filtro): arquitetura de busca e teorema CAP em Relatórios Técnicos",
            "query": "banco de dados por serviço busca semântica vetorial consistência eventual CAP",
            "document_type": "Relatório Técnico",
            "expected_category": "engenharia_software_busca",
        },
        {
            "id": "HYB-02",
            "description": "Busca Híbrida (RRF: Texto Completo + Vetorial Semântico + Filtro): sinistro e cobertura de apólice de seguro em Contratos",
            "query": "indenização de sinistro franquia e cobertura patrimonial da seguradora",
            "document_type": "Contrato",
            "expected_category": "seguros_apolices",
        },
    ],
}


def main() -> None:
    out_dir = Path(__file__).resolve().parent
    docs = generate_documents()
    out_path = out_dir / "documents_75.json"
    out_path.write_text(json.dumps(docs, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] Dataset gerado com sucesso: {len(docs)} documentos salvos em {out_path}")


if __name__ == "__main__":
    main()
