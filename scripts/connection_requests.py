"""Compatibility entry point. All request types use resource_requests."""
from resource_requests import *

if __name__=='__main__':
    import runpy
    runpy.run_module('resource_requests',run_name='__main__')
