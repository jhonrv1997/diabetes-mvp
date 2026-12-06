#!/usr/bin/env python3
"""
Evaluación independiente del modelo CNN-BiLSTM (IE3, IE5 y latencia V4).

Uso:
  1) Evaluar modelo ya guardado contra conjunto independiente (sin data leakage):
     cd backend/
     python evaluate_model.py

  2) Reentrenar con split 80/20 limpio (hold-out antes de escalar/aumentar) y evaluar:
     cd backend/
     python evaluate_model.py --retrain
"""

import argparse
import os
import sys
import time
import numpy as np
from sklearn.model_selection import train_test_split
from sklearn.metrics import (
    confusion_matrix,
    accuracy_score,
    precision_score,
    recall_score,
    f1_score,
    roc_auc_score,
)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from train_model import (
    generate_synthetic_dataset,
    N_PATIENTS,
    SEQ_LENGTH,
    N_FEATURES,
    MODEL_SAVE_PATH,
    RANDOM_SEED,
)
from app.services.ml_model import DiabetesRiskModel

def evaluate(model_service: DiabetesRiskModel, X_g_test: np.ndarray, X_c_test: np.ndarray, y_test: np.ndarray, threshold: float = 0.5):
    X_g_norm = model_service._normalize_glucose(X_g_test)
    X_c_norm = model_service._normalize_clinical(X_c_test)

    y_prob = model_service.model.predict([X_g_norm, X_c_norm], verbose=0).flatten()
    y_pred = (y_prob >= threshold).astype(int)
    # y_test can be soft labels (continuous risk scores): binarize at the
    # same threshold. (`.astype(int)` alone would truncate 0.7 → 0.)
    y_true = (y_test >= threshold).astype(int)

    # Matriz de confusión: [[VN, FP], [FN, VP]]
    tn, fp, fn, tp = confusion_matrix(y_true, y_pred).ravel()

    accuracy = accuracy_score(y_true, y_pred) * 100.0
    sensitivity = recall_score(y_true, y_pred) * 100.0          # Sensibilidad (VP / (VP + FN))
    specificity = (tn / (tn + fp)) * 100.0 if (tn + fp) else 0.0 # Especificidad (VN / (VN + FP))
    precision = precision_score(y_true, y_pred) * 100.0
    f1 = f1_score(y_true, y_pred) * 100.0
    auc = roc_auc_score(y_true, y_prob)

    # Medición real de latencia por paciente (20 muestras) para protocolo V4
    n_bench = min(20, len(y_true))
    latencies_ms = []
    for i in range(n_bench):
        clinical_dict = {
            "age": float(X_c_test[i, 0]),
            "bmi": float(X_c_test[i, 1]),
            "systolic_bp": float(X_c_test[i, 2]),
            "diastolic_bp": float(X_c_test[i, 3]),
            "family_diabetes": float(X_c_test[i, 4]),
            "hypertension": float(X_c_test[i, 5]),
        }
        t0 = time.perf_counter()
        model_service.predict(X_g_test[i, :, 0].tolist(), clinical_dict)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

    print("\n" + "=" * 64)
    print("RESULTADOS REALES DE VALIDACIÓN")
    print("=" * 64)
    print(f"Total muestra prueba (N) : {len(y_true)}")
    print(f"Positivos reales (P)     : {int(tp + fn)}")
    print(f"Negativos reales (N_neg) : {int(tn + fp)}")
    print(f"Umbral clasificación     : {threshold:.2f}")
    print("-" * 64)
    print(f"VP (True Positives)      : {tp}")
    print(f"FN (False Negatives)     : {fn}")
    print(f"FP (False Positives)     : {fp}")
    print(f"VN (True Negatives)      : {tn}")
    print("-" * 64)
    print(f"Exactitud (IE3)          : {accuracy:.2f}%")
    print(f"Sensibilidad (IE5)       : {sensitivity:.2f}%")
    print(f"Especificidad (IE5)      : {specificity:.2f}%")
    print(f"Precisión                : {precision:.2f}%")
    print(f"F1-Score                 : {f1:.2f}%")
    print(f"AUC-ROC                  : {auc:.4f}")
    print("-" * 64)
    print(f"Latencia media inferencia: {np.mean(latencies_ms):.2f} ms (máx: {np.max(latencies_ms):.2f} ms)")
    print("=" * 64 + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--retrain", action="store_true", help="Reentrenar con split 80/20 limpio antes de evaluar")
    parser.add_argument("--test-size", type=int, default=200, help="Tamaño del set independiente si se carga modelo guardado")
    parser.add_argument("--threshold", type=float, default=0.5, help="Umbral de decisión binaria")
    args = parser.parse_args()

    if args.retrain:
        X_g, X_c, y = generate_synthetic_dataset(n_patients=N_PATIENTS, seq_length=SEQ_LENGTH, seed=RANDOM_SEED)
        # y now contains soft labels (continuous risk scores): stratify on
        # their binarization at 0.5.
        X_g_train, X_g_test, X_c_train, X_c_test, y_train, y_test = train_test_split(
            X_g, X_c, y, test_size=0.2, stratify=(y >= 0.5).astype(int), random_state=RANDOM_SEED
        )
        model_service = DiabetesRiskModel()
        model_service.build_model(seq_length=SEQ_LENGTH, n_features=N_FEATURES)
        model_service.train(
            X_glucose=X_g_train,
            X_clinical=X_c_train,
            y=y_train,
            epochs=50,
            batch_size=32,
            validation_split=0.2,
            n_augment=3,
            use_cross_validation=True,
            n_folds=3,
        )
        model_service.save(MODEL_SAVE_PATH)
    else:
        if not os.path.exists(os.path.join(MODEL_SAVE_PATH, "model.keras")):
            raise FileNotFoundError(
                f"No existe modelo guardado en {MODEL_SAVE_PATH}. Ejecuta primero: python evaluate_model.py --retrain"
            )
        model_service = DiabetesRiskModel(model_path=MODEL_SAVE_PATH)
        # Semilla distinta (2026 != 42) para garantizar pacientes 100% independientes del entrenamiento
        X_g_test, X_c_test, y_test = generate_synthetic_dataset(
            n_patients=args.test_size, seq_length=SEQ_LENGTH, seed=2026
        )

    evaluate(model_service, X_g_test, X_c_test, y_test, threshold=args.threshold)


if __name__ == "__main__":
    main()