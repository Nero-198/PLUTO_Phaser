#weight計算
#Wn = Anexp(jΦn)
#An = 10**(dB/10) or liner

import numpy as np

def weight_calculation(dB, Phin):
    """
    Calculate the weight Wn based on dB and Phin.

    Parameters:
    dB (float): The level in dB.
    Phin (float): The phase in radians.

    Returns:
    complex: The calculated weight Wn.
    """
    An = 10 ** (dB / 10)  # Convert dB to linear scale
    Wn = An * np.exp(1j * Phin)  # Calculate the weight
    return Wn

def weight_calculation_linear(An, Phin):
    """
    Calculate the weight Wn based on linear amplitude An and Phin.

    Parameters:
    An (float): The linear amplitude.
    Phin (float): The phase in radians.

    Returns:
    complex: The calculated weight Wn.
    """
    Wn = An * np.exp(1j * Phin)  # Calculate the weight
    return Wn