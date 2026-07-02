from bench.dsl import *

DESCRIPTION = "This test case checks if the model can say how to properly get the end of a slice."

TAGS = ['explain', 'python']

question = """
How do I get sice(0, 5).end?
"""

TestWhatIsSlice = question >> LLMRun() >> SubstringEvaluator(".stop")
