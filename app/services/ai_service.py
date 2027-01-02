import calendar
import logging
from datetime import datetime, date, timedelta
import pandas as pd
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy import select
from sqlalchemy.orm import Session
from mlxtend.preprocessing import TransactionEncoder
from mlxtend.frequent_patterns import apriori, association_rules
from prophet import Prophet
from sklearn.ensemble import IsolationForest
from app.controllers.expense_category_controller import get_expense_category_by_id
from app.controllers.insights_controller import add_new_insight_investigator
from app.controllers.transaction_controller import get_transaction_title_by_id
from app.core.database import SessionLocal # usado isso para rotinas automáticas
from app.models.balance_forecast import Balance_forecast
from app.models.expense import Expense
from app.models.expense_category import Expense_category
from app.models.user import User
from app.models.ia_insights import Ia_insights
from app.services.ai_processor import generate_behavioral_insights
from statsmodels.tsa.stattools import acf

logger = logging.getLogger(__name__)


def get_data_users(db: Session):
    try:
        stmt = (select(User.id).where(User.subscriber == True))
        ids_of_users = db.execute(stmt).scalars().all()
        return ids_of_users
    except Exception:
        logger.error("Error occurred while fetching user data")
        return []
    

def get_expenses_by_user_id(user_id: int, db: Session):
    try:
        stmt = select(Expense.date, Expense_category.name.label('category_name')).join(
            Expense_category, Expense.category == Expense_category.id
        ).where(
            Expense.user_id == user_id,
            Expense.type_expense == False,
            Expense.is_activated == True,
            Expense.is_deleted == False
        )
        
        transacoes = db.execute(stmt).all()
        return transacoes
    except Exception:
        logger.error("Error occurred while fetching expenses")
        return []


def get_daily_balances_by_user_id(user_id: int, db: Session):
    try:
        # Aprimorar p ver a quantidade de dias de transações q irá pegar, por enq ta pegando td
        today = date.today()
        stmt = (select(Expense.date, Expense.value, Expense.type_expense)
                .where(Expense.user_id == user_id, Expense.is_activated == True, Expense.date <= today, Expense.is_deleted == False)
                .order_by(Expense.date.asc()))
        transactions = db.execute(stmt).all()
        
        if not transactions:
            return None

        df = pd.DataFrame(transactions, columns=['date', 'value', 'type_expense'])
        
        # 🔥 CORREÇÃO: Usar .dt.normalize() em vez de .dt.date
        # Isso zera as horas (00:00:00) mas mantém no formato Timestamp do Pandas para não bugar o calendário
        df['date'] = pd.to_datetime(df['date']).dt.normalize()
        
        # Garante que os valores numéricos sejam tratados como float
        df['real_amount'] = df.apply(lambda row: float(row['value']) if row['type_expense'] else -float(row['value']), axis=1)

        daily_summary = df.groupby('date')['real_amount'].sum().reset_index()
        daily_summary.set_index('date', inplace=True)
        
        # 🔥 CORREÇÃO: Usando pd.Timestamp para pegar hoje à meia-noite (alinha perfeitamente com o normalize)
        last_day = max(daily_summary.index.max(), pd.Timestamp.today().normalize())
        
        full_calendar = pd.date_range(start=daily_summary.index.min(), end=last_day, freq='D')
        daily_summary = daily_summary.reindex(full_calendar)
        
        daily_summary['real_amount'] = daily_summary['real_amount'].fillna(0)
        daily_summary['balance'] = daily_summary['real_amount'].cumsum()
        daily_summary.reset_index(names='date', inplace=True)

        df_prophet = daily_summary[['date', 'balance']].rename(columns={'date': 'ds', 'balance': 'y'})
        
        return df_prophet

    except Exception:
        logger.error("Error occurred while fetching daily balances")
        return []


def get_full_expenses_by_user_id(user_id: int, db: Session):
    try:
        thirty_days_ago = datetime.now() - timedelta(days=30)
        stmt = select(Expense).where(
            Expense.user_id == user_id,
            Expense.type_expense == False,
            Expense.is_activated == True,
            Expense.date >= thirty_days_ago,
            Expense.is_deleted == False
        )
        transacoes = db.execute(stmt).scalars().all()
        return transacoes
    except Exception:
        logger.error("Error occurred while fetching full expenses")
        return []


def training_prophet_model():
    try:
        db = SessionLocal()
        ids_users = get_data_users(db)

        for user_id in ids_users:
            df_prophet = get_daily_balances_by_user_id(user_id, db)
            if df_prophet is None or len(df_prophet) < 10:
                continue

            model = Prophet(daily_seasonality=False)
            model.fit(df_prophet)

            # 🔥 1. DINAMIZANDO OS DIAS (Respondendo seu comentário)
            # Vamos calcular quantos dias faltam para acabar o mês atual!
            hoje = datetime.today()
            ultimo_dia_do_mes = calendar.monthrange(hoje.year, hoje.month)[1]
            dias_para_o_fim_do_mes = ultimo_dia_do_mes - hoje.day
            
            # Se faltar menos de 5 dias pro fim do mês, joga pelo menos 15 dias pra ter gráfico.
            # Se não, prevê exatamente até o dia 30/31!
            periodos_futuro = max(15, dias_para_o_fim_do_mes)

            future = model.make_future_dataframe(periods=periodos_futuro)
            forecast = model.predict(future)

            # 🔥 A SOLUÇÃO DO BUG ESTÁ AQUI:
            # Forçamos a coluna 'ds' original a virar datetime64 igual a do Prophet antes de juntar
            df_prophet['ds'] = pd.to_datetime(df_prophet['ds'])

            # 🔥 2. O QUE O MERGE FAZ? (Respondendo seu comentário)
            # Pense no pd.merge como um "LEFT JOIN" do banco de dados.
            # O forecast tem o futuro (mas não tem o saldo real do passado).
            # O df_prophet tem o saldo real do passado (mas não tem o futuro).
            # O merge gruda os dois usando a data ('ds') como chave. Onde não tem saldo real (no futuro), ele bota NaN.
            merged_df = pd.merge(forecast[['ds', 'yhat', 'yhat_lower', 'yhat_upper']],
                                 df_prophet[['ds', 'y']],
                                 on='ds', how='left')
            
            records_to_upsert = []
            for index, row in merged_df.iterrows():
                records_to_upsert.append({
                    "user_id": user_id,
                    "target_date": row['ds'].date(), # Como agora é datetime64, o .date() funciona perfeito aqui pro Banco!
                    "real_balance": row['y'] if pd.notna(row['y']) else None,
                    "predicted_balance": row['yhat'],
                    "band_min": row['yhat_lower'],
                    "band_max": row['yhat_upper']
                })

            stmt = insert(Balance_forecast).values(records_to_upsert)
            stmt = stmt.on_conflict_do_update(
                constraint='uq_user_target_date',
                set_={
                    'predicted_balance': stmt.excluded.predicted_balance,
                    'band_min': stmt.excluded.band_min,
                    'band_max': stmt.excluded.band_max,
                    'real_balance': stmt.excluded.real_balance
                })
            
            db.execute(stmt)
            db.commit()

    except Exception:
        db.rollback()
        logger.error("Error occurred during Prophet model training")
    finally:
        db.close()


def training_model():
    
    db = SessionLocal() 
    try:
        ids_users = get_data_users(db)
        data_for_gemini = []

        for id in ids_users:
            transactions_user = get_expenses_by_user_id(id, db)
            if not transactions_user or len(transactions_user) < 5:
                continue
            df = pd.DataFrame(transactions_user, columns=['date', 'category_name'])
            df['date'] = pd.to_datetime(df['date']).dt.date
            df = df.dropna(subset=['category_name'])
            groups = df.groupby('date')['category_name'].apply(list).tolist()

            if len(groups) < 5:
                continue

            te = TransactionEncoder()
            te_ary = te.fit(groups).transform(groups)
            df_ia = pd.DataFrame(te_ary, columns=te.columns_)
            try:
                frequent_itemsets = apriori(df_ia, min_support=0.05, use_colnames=True)
                rules = association_rules(frequent_itemsets, metric='confidence', min_threshold=0.60)
            except Exception:
                logger.error("Error running Apriori association rules")
                continue

            if rules.empty:
                continue

            rules = rules.sort_values(by=['lift', 'confidence'], ascending=[False, False])
            best_rule = rules.head(1).iloc[0]
            if best_rule['lift'] > 1:
                cause = list(best_rule['antecedents'])[0]
                consequence = list(best_rule['consequents'])[0]

                data_for_gemini.append({
                    'user_id': id,
                    'rule': f"{cause} -> {consequence}"
                })

        if data_for_gemini:
            insights_text = generate_behavioral_insights(data_for_gemini)
            for item in insights_text:
                add_new_insight_investigator(
                    user_id=item['user_id'],
                    title="Comportamento Financeiro",
                    text_content=item['insight'],
                    db=db
                )

    except Exception:
        db.rollback() # Se der erro grave, cancela tudo para não sujar o banco
        logger.error("Critical error in behavioral insights pipeline")
    finally:
        db.close() # Sempre fecha o telefone na cara do banco de dados no final!



def training_anomalies_model_detect():
    db = SessionLocal()
    try:
        ids_users = get_data_users(db)
        for user_id in ids_users:
            transactions_user = get_full_expenses_by_user_id(user_id, db)
            if not transactions_user or len(transactions_user) < 8:
                continue

            anomalies = detect_anomalies(transactions_user)
            if anomalies:
                # Aqui você pode adicionar lógica para salvar as anomalias no banco de dados ou enviar alertas
                for anomalia in anomalies:
                    # Aqui você salva o insight no banco de dados do Onyx
                    novo_insight = Ia_insights(
                        user_id=user_id,
                        type_insight="anomalie",
                        text_content=f"Foi detectado um gasto incomum, nos últimos 30 dias, no valor de R$ {anomalia['valor']}, com título do gasto {get_transaction_title_by_id(db, int(anomalia['id_transacao']))}, na categoria {get_expense_category_by_id(anomalia['categoria_id'], user_id, db)}, com a descrição: \"{anomalia['descricao']}\"",
                        title="Alerta de Anomalia Financeira"
                    )
                    db.add(novo_insight)
                    db.commit()

    except Exception:
        db.rollback()
        logger.error("Critical error in anomaly detection pipeline")
    finally:
        db.close()


def training_cycles_model_detect():
    db = SessionLocal()
    try:
        ids_users = get_data_users(db)
        for user_id in ids_users:
            # Reutilizando a função que busca o objeto Expense inteiro
            transactions_user = get_full_expenses_by_user_id(user_id, db)

            if not transactions_user:
                continue

            ciclos_detectados = detect_hidden_cycles(transactions_user)
            
            if ciclos_detectados:
                for ciclo in ciclos_detectados:
                    texto_insight = (f"Notamos que a cada {ciclo['ciclo_dias']} dias você tem gastos nessa categoria. "
                                     f"Faltam {ciclo['dias_faltantes']} dias para o próximo ciclo provável. "
                                     f"O valor na última vez foi de R$ {ciclo['ultimo_valor']:.2f}.")
                    
                    novo_insight = Ia_insights(
                        user_id=user_id,
                        type_insight="ALERTA_CICLO",
                        text_content=texto_insight,
                        transacao_id=None,
                        title="Ciclo de Gasto Identificado"
                    )
                    db.add(novo_insight)
                
                db.commit() # Salvando no Onyx!
                
    except Exception:
        db.rollback()
        logger.error("Critical error in hidden cycles detection pipeline")
    finally:
        db.close()


def detect_anomalies(transacoes: list):
    # 1. Se o usuário for muito novo e tiver poucas transações, 
    # o modelo não tem padrão suficiente para aprender.
    if len(transacoes) < 15:
        return []

    # 2. Transformando a lista de objetos do SQLAlchemy em um DataFrame do Pandas
    dados = []
    for t in transacoes:
        dados.append({
            'id_transacao': str(t.id),
            'valor': float(t.value),       
            'dia_do_mes': t.date.day,      
            'categoria_id': t.category,    
            'descricao': t.description     
        })
    
    df = pd.DataFrame(dados)

    # 3. Preparando os dados para a IA (O modelo só entende números)
    # Estamos cruzando o Valor do gasto com o Dia e a Categoria
    X = df[['valor', 'dia_do_mes', 'categoria_id']]

    # 4. Configurando e Treinando o Isolation Forest
    # contamination=0.02 significa que assumimos que, no máximo, 2% das transações são anômalas
    modelo = IsolationForest(contamination=0.03, random_state=42, n_estimators=200)

    # 5. O predict retorna '1' para normal e '-1' para anomalia
    df['is_anomalia'] = modelo.fit_predict(X)

    # 6. Filtramos apenas as bizarrices (onde o resultado foi -1)
    anomalias_df = df[df['is_anomalia'] == -1]

    # Convertendo de volta para uma lista de dicionários para facilitar o uso
    retorno_anomalias = anomalias_df.to_dict('records')
    
    return retorno_anomalias


def detect_hidden_cycles(transacoes: list):
    # Precisa de um histórico razoável para achar ciclos
    if len(transacoes) < 10:
        return []

    dados = []
    for t in transacoes:
        dados.append({
            'id_transacao': str(t.id),
            'dia_exato': pd.to_datetime(t.date).normalize(),
            'categoria_id': t.category, 
            'valor': float(t.value)
        })
    
    df = pd.DataFrame(dados)
    alertas = []

    categorias = df['categoria_id'].unique()
    
    data_min = df['dia_exato'].min()
    data_max = df['dia_exato'].max()
    calendario_completo = pd.date_range(start=data_min, end=data_max, freq='D')

    for cat in categorias:
        df_cat = df[df['categoria_id'] == cat]
        
        if len(df_cat) < 3:
            continue
            
        serie_diaria = df_cat.groupby('dia_exato').size().reindex(calendario_completo, fill_value=0)
        
        lags_max = min(90, len(serie_diaria) - 1)
        
        if lags_max < 14:
            continue
            
        acf_valores = acf(serie_diaria, nlags=lags_max, fft=True)
        
        for lag in range(14, len(acf_valores)):
            correlacao = acf_valores[lag]
            
            if correlacao > 0.45:
                ultima_compra = df_cat['dia_exato'].max()
                proxima_provavel = ultima_compra + pd.Timedelta(days=lag)
                
                dias_faltantes = (proxima_provavel - pd.Timestamp.today().normalize()).days
                
                # Só gera o Insight se o ciclo estiver para estourar nos próximos 7 dias
                if 0 <= dias_faltantes <= 7:
                    alertas.append({
                        'categoria_id': cat,
                        'ciclo_dias': lag,
                        'dias_faltantes': dias_faltantes,
                        'proxima_data': proxima_provavel.strftime('%d/%m/%Y'),
                        'ultimo_valor': df_cat[df_cat['dia_exato'] == ultima_compra]['valor'].sum()
                    })
                    break
    
    return alertas