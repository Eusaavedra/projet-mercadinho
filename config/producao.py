# ==========================================
# AMBIENTE DE PRODUÇÃO
# ==========================================

import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Caminho do banco real do cliente
DATABASE = os.path.join(BASE_DIR, 'banco', 'mercadinho.db')

# ⚠️ NUNCA deixe DEBUG = True no cliente!
DEBUG = False

NOME_EMPRESA = "CONVENIÊNCIA M.M"
NOME_SISTEMA = "VendaFácil"
